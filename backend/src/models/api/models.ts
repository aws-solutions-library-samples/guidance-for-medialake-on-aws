/**
 * Zod validation schemas for all Models Service request/response types.
 *
 * Organized into sections:
 *   1. Shared sub-schemas (reused across multiple request types)
 *   2. Invocation schemas (invoke, embed, image-generate, batch)
 *   3. CRUD schemas (models, routers, providers, policies)
 *   4. Query parameter schemas (search, list-jobs)
 *
 * All schemas export both the Zod object and the inferred TypeScript type.
 *
 */

import { z } from 'zod';
import type { ModelAccess, ProviderType } from '../domain/models.js';

// ─── Common Patterns ──────────────────────────────────────────────────

/** Model ID: 1-64 lowercase alphanumeric + hyphens */
const modelIdPattern = /^[a-z0-9-]{1,64}$/;

const ModelIdSchema = z
    .string()
    .min(1)
    .max(64)
    .regex(modelIdPattern, 'Must be 1-64 characters: lowercase letters, digits, hyphens');

/** `''` → `undefined`, so an optional id a client sends blank reads as "not supplied". */
const blankToUndefined = (value: unknown): unknown =>
    typeof value === 'string' && value.trim() === '' ? undefined : value;

/**
 * The provider-type values, declared once.
 *
 * Two schemas need this list (`ModelReferenceSchema` below and
 * `ProviderTypeSchema` further down), and they used to spell it out separately —
 * so a new provider was accepted by one and rejected by the other with no
 * typecheck error. Keep this in step with `ProviderType` in `domain/models.ts`.
 */
const PROVIDER_TYPE_VALUES = [
    'bedrock',
    'fireworks',
    'fal',
    'meta',
    'twelvelabs',
    'higgsfield',
    'elevenlabs',
    'audioshake',
    'huggingface',
    'aws-transcribe',
    'custom',
    'internal',
] as const satisfies readonly ProviderType[];

/**
 * A unified invoke target: an alias id, a direct provider-model reference, or a
 * bare string ("alias-id" | "providerId/providerModelId"). The resolver
 * (coerceModelReference) normalizes all of these.
 */
export const ModelReferenceSchema = z.union([
    z.string().min(1).max(512),
    z.object({ aliasId: ModelIdSchema }),
    z.object({
        providerId: z.enum(PROVIDER_TYPE_VALUES),
        providerModelId: z.string().min(1).max(256),
        region: z.string().min(1).max(64).optional(),
    }),
]);

// ─── 1. Shared Sub-Schemas ────────────────────────────────────────────

/** Message content: plain text or structured content blocks */
const TextContentSchema = z.object({
    type: z.literal('text'),
    text: z.string().min(1),
});

const MediaRefSchema = z
    .object({
        kind: z.enum(['s3', 'url', 'asset']),
        bucket: z.string().optional(),
        key: z.string().optional(),
        url: z.string().url().optional(),
        assetId: z.string().min(1).max(256).optional(),
        accepts: z.array(z.string().min(1).max(128)).max(8).optional(),
    })
    .superRefine((ref, ctx) => {
        // Each kind names its own required field so a mismatch fails at
        // validation with the field named, not downstream as an unreachable
        // media reference.
        if (ref.kind === 'asset' && !ref.assetId) {
            ctx.addIssue({
                code: 'custom',
                path: ['assetId'],
                message: "ref.kind 'asset' requires assetId",
            });
        }
        if (ref.kind === 'url' && !ref.url) {
            ctx.addIssue({
                code: 'custom',
                path: ['url'],
                message: "ref.kind 'url' requires url",
            });
        }
    });

const MediaContentSchema = z.object({
    type: z.literal('media'),
    mediaType: z.enum(['image', 'video', 'audio', 'document']),
    ref: MediaRefSchema,
});

const MessageContentSchema = z.discriminatedUnion('type', [
    TextContentSchema,
    MediaContentSchema,
]);

export const MessageSchema = z.object({
    role: z.enum(['system', 'user', 'assistant']),
    content: z.union([z.string().min(1), z.array(MessageContentSchema).min(1)]),
});
export type Message = z.infer<typeof MessageSchema>;

export const ToolSchema = z.object({
    name: z.string().min(1).max(128),
    description: z.string().max(1024),
    argumentsSchema: z.record(z.string(), z.unknown()),
});
export type Tool = z.infer<typeof ToolSchema>;

const SEMVER = /^\d+\.\d+\.\d+$/;
const RANGE = /^\^\d+(\.\d+){0,2}$/;

/**
 * A Prompt Service reference to compile for this invocation.
 *
 * Exactly one of `promptRef` (a catalog prompt by id or slug with at most one of
 * `range` | `label` | `version`, or `draft: true`) or `inline` (prompt content a
 * node carries, standard type only). `variables` are the render-time values;
 * `.strict()` rejects any key not declared here.
 */
export const PromptRefSchema = z
    .object({
        type: z.literal('prompt_service'),
        promptRef: z
            .object({
                promptId: z.string().min(1),
                range: z.string().regex(RANGE, 'range must be ^<major>').optional(),
                label: z.string().min(1).max(32).optional(),
                version: z.string().regex(SEMVER, 'version must be MAJOR.MINOR.PATCH').optional(),
                draft: z.boolean().optional(),
            })
            .strict()
            .refine(
                (ref) =>
                    [ref.range, ref.label, ref.version, ref.draft].filter((x) => x !== undefined && x !== false)
                        .length <= 1,
                { message: 'Specify at most one of range, label, version or draft' },
            )
            .optional(),
        inline: z.record(z.string(), z.unknown()).optional(),
        variables: z.record(z.string(), z.unknown()).default({}),
    })
    .strict()
    .refine((ref) => Boolean(ref.promptRef) !== Boolean(ref.inline), {
        message: 'Specify exactly one of promptRef or inline',
    });
export type PromptRef = z.infer<typeof PromptRefSchema>;

export const MetadataSchema = z.object({
    traceId: z.string().optional(),
    pipelineStep: z.string().optional(),
    agentId: z.string().optional(),
    userId: z.string().optional(),
    // Pipeline correlation, and — for the async transcribe path — the
    // IDEMPOTENCY key. Pipeline nodes have always sent these four; Zod strips
    // unknown keys by default, so they were silently discarded at the boundary
    // and every retry of transcribe-submit started a second billable Amazon
    // Transcribe job. Declaring them is what makes a stable job name possible.
    pipelineId: z.string().optional(),
    executionId: z.string().optional(),
    nodeId: z.string().optional(),
    instanceId: z.string().optional(),
    /** Request tags an alias route's `conditions.tags` can match on. */
    tags: z.array(z.string().min(1).max(128)).max(20).optional(),
    /**
     * Keep the provider's content safety checks on (default). `false` needs the
     * caller to hold `models:disable_safety` and is recorded on the invocation.
     */
    safetyChecker: z.boolean().optional(),
    /**
     * Where the call comes from, for the prompt execution record. A
     * header names the service; this says which of its surfaces (`chat`).
     */
    source: z.string().max(64).optional(),
});
export type RequestMetadata = z.infer<typeof MetadataSchema>;

export const RoutingStrategySchema = z.enum([
    'rule_based',
    'cost_optimized',
    'latency_optimized',
    'weighted',
]);

export const RouteConditionsSchema = z.object({
    priority: z.number().int().min(1).max(1000),
    /** Traffic share under the `weighted` strategy; ignored otherwise. */
    weight: z.number().int().min(0).max(10_000).optional(),
    maxInputTokensLt: z.number().int().positive().optional(),
    tenantIdIn: z.array(z.string().min(1)).optional(),
    latencyTier: z.enum(['fast', 'standard', 'slow']).optional(),
    costTierMax: z.enum(['low', 'medium', 'high']).optional(),
    tags: z.array(z.string().min(1)).optional(),
});
export type RouteConditions = z.infer<typeof RouteConditionsSchema>;

export const RetryConfigSchema = z.object({
    maxRetries: z.number().int().min(0).max(10).default(3),
    backoffMultiplier: z.number().min(1).max(10).default(2),
    initialDelayMs: z.number().int().min(100).max(30000).default(1000),
});
export type RetryConfig = z.infer<typeof RetryConfigSchema>;

/**
 * Rates for one set of billing conditions. Every rate is optional because a model
 * carries rates only for the units it bills on — an image model has no token rate,
 * and 0 would assert that its tokens are free rather than that it has none.
 */
export const RateCardSchema = z.object({
    inputPer1kTokens: z.number().min(0).optional(),
    outputPer1kTokens: z.number().min(0).optional(),
    /** Cache-read / cache-write token rates (~0.1x and ~1.25x of input). */
    cacheReadPer1kTokens: z.number().min(0).optional(),
    cacheWritePer1kTokens: z.number().min(0).optional(),
    /** USD per image, per megapixel of output, per diffusion step. */
    perImage: z.number().min(0).optional(),
    perMegapixel: z.number().min(0).optional(),
    perInferenceStep: z.number().min(0).optional(),
    /** USD per SECOND of audio / video — divide a per-minute quote by 60. */
    perAudioSecond: z.number().min(0).optional(),
    perVideoSecond: z.number().min(0).optional(),
    /** USD per 1,000 characters of speech input, and per 1,000 billable calls. */
    per1kCharacters: z.number().min(0).optional(),
    per1kRequests: z.number().min(0).optional(),
    /** USD per second of provider compute, for GPU-time deployments. */
    perComputeSecond: z.number().min(0).optional(),
    /**
     * USD per provider CREDIT (AudioShake bills every task target in credits and
     * publishes no USD rate). Declared so Zod does not strip it from an
     * operator-supplied card.
     */
    perCredit: z.number().min(0).optional(),
});

/** Rate fields that must be supplied together, or not at all. */
const TOKEN_PAIR_COMPLETE = (rates: z.infer<typeof RateCardSchema>) =>
    (rates.inputPer1kTokens === undefined) === (rates.outputPer1kTokens === undefined);

const TOKEN_PAIR_MESSAGE =
    'inputPer1kTokens and outputPer1kTokens must be supplied together: a half-priced ' +
    'token pair silently drops one side of the charge';

export const ModelMetadataSchema = z.object({
    maxInputTokens: z.number().int().positive().optional(),
    maxOutputTokens: z.number().int().positive().optional(),
    family: z.string().optional(),
    latencyTier: z.enum(['fast', 'standard', 'slow']).optional(),
    costTier: z.enum(['low', 'medium', 'high']).optional(),
    pricing: RateCardSchema.extend({
        currency: z.string().default('USD'),
        /**
         * Rate tables for a BILLING MODE (`batch`). Strict at pricing time: an
         * invocation running under a mode the model has no table for is reported
         * unknown rather than priced at the base rate, which would be double the
         * truth for batch.
         */
        variants: z.record(z.string(), RateCardSchema).optional(),
        /**
         * Rate tables for an OUTPUT TIER (`standard-1024x1024`). Best-effort: most
         * endpoints charge one rate for every tier, so an absent table means the
         * base rate applies.
         */
        tiers: z.record(z.string(), RateCardSchema).optional(),
    })
        .refine(TOKEN_PAIR_COMPLETE, { message: TOKEN_PAIR_MESSAGE })
        .refine(
            (p) =>
                Object.entries(p).some(
                    ([key, value]) =>
                        key !== 'currency' &&
                        key !== 'variants' &&
                        key !== 'tiers' &&
                        value !== undefined,
                ) ||
                p.variants !== undefined ||
                p.tiers !== undefined,
            {
                message:
                    'pricing must carry at least one rate: a token pair, perImage, ' +
                    'perMegapixel, perInferenceStep, perAudioSecond, perVideoSecond, ' +
                    'per1kCharacters, perComputeSecond, per1kRequests, or perCredit',
            },
        )
        .optional(),
});
export type ModelMetadata = z.infer<typeof ModelMetadataSchema>;

// ─── 2. Invocation Schemas ────────────────────────────────────────────

/**
 * A separation target id (`input.stems`), for AudioShake an AudioShake model id.
 *
 * AudioShake's ids are short words (`vocals`, `other-x-guitar`, `multi_voice`), so the
 * bound is theirs with room to spare. It also keeps a path, a URL or prose out of a
 * field that becomes part of a provider request and a catalog key.
 */
const StemIdSchema = z
    .string()
    .regex(/^[a-z0-9][a-z0-9_-]{0,63}$/i, 'a stem id is 1-64 letters, digits, "_" or "-"');

export const InvokeRequestSchema = z.object({
    model: ModelReferenceSchema,
    mode: z
        .enum([
            'chat',
            'image-generate',
            'image-process',
            'audio-transcribe',
            // TwelveLabs Pegasus. A distinct mode rather than `chat` because the
            // transport has no messages array and the result is time-coded
            // segments, not an assistant turn.
            'video-analyze',
            // Audio intelligence. Distinct modes for the same reason: the input is
            // an S3 URI plus optional region hints, and the result is written to S3
            // rather than returned — see the audio-intelligence design doc.
            'audio-separate',
            'audio-structure',
            // Internal-Lambda ONNX inference (m2c-v6 native diarization). Async-only:
            // see the InvocationType note in domain/events.ts.
            'audio-segment',
            'audio-embed',
            'text-segment',
            // Forced alignment: word timings for a transcript this caller already has.
            // Not a recogniser — the transcript is an input. Async-only for the same
            // reason as its three siblings.
            'audio-align',
            // AudioShake analysis: who speaks when, where music plays, and which music
            // it is. Async-only like `audio-separate` — each is one AudioShake task over
            // `input.audioUri` — and the result is a JSON document written to S3.
            'audio-diarize',
            'audio-detect-music',
            'audio-identify-music',
            'custom',
        ])
        .default('chat'),
    stream: z.boolean().default(false),
    input: z.object({
        messages: z.array(MessageSchema).min(1).optional(),
        tools: z.array(ToolSchema).optional(),
        toolChoice: z.enum(['auto', 'required', 'none']).optional(),
        temperature: z.number().min(0).max(2).optional(),
        maxTokens: z.number().int().min(1).max(1000000).optional(),
        /**
         * Extended reasoning effort for models that support it (Amazon Nova 2 on Bedrock:
         * `reasoningConfig.maxReasoningEffort`). Typed rather than a free provider-options
         * passthrough so a caller cannot set arbitrary provider request fields. Ignored for
         * providers without a mapping. `high` drops temperature/maxTokens (Nova 2 refuses them).
         */
        reasoning: z.object({ effort: z.enum(['low', 'medium', 'high']) }).strict().optional(),
        // ── mode: 'video-analyze' ─────────────────────────────────────
        /** URL of the video to analyse; Pegasus fetches the bytes itself. */
        videoUrl: z.string().url().max(4096).optional(),
        /**
         * An `s3://` URI of the video. Presigned by the service with a TTL long
         * enough for a queued provider task, which is why a pipeline node should
         * send this rather than minting its own short-lived URL.
         */
        videoS3Uri: z.string().regex(/^s3:\/\/[^/]+\/.+/, 'must be an s3://bucket/key URI').max(4096).optional(),
        /** A video already uploaded to TwelveLabs, referenced by its asset id. */
        videoId: z.string().min(1).max(256).optional(),
        /** Analysis window, in seconds of the video's own timeline. */
        analysisStartSec: z.number().min(0).optional(),
        analysisEndSec: z.number().min(0).optional(),
        /** Segment length bounds for segmentation, in seconds (TwelveLabs minimum 2). */
        minSegmentDurationSec: z.number().min(2).optional(),
        maxSegmentDurationSec: z.number().min(2).optional(),
        /**
         * Duration of the video being analysed, in seconds, when the caller knows it.
         *
         * Pegasus bills per second of input video, and neither transport reports the
         * seconds it processed, so without this the call is recorded with no video
         * seconds and its cost resolves as unknown rather than understated. On Amazon
         * Bedrock it also lets an over-length video be refused before the call.
         * Declared because Zod strips undeclared keys (see `audioS3Uri` below).
         */
        mediaDurationSec: z.number().positive().max(7 * 24 * 3600).optional(),
        // ── mode: 'audio-transcribe' ──────────────────────────────────
        // A URL rather than inline bytes on purpose: API Gateway caps a request
        // body at 10 MB, which is roughly seven minutes of 128 kbps audio, so
        // base64 would put an arbitrary ceiling on asset length. The caller
        // supplies a short-lived fetchable URL (the `presign-url` node mints
        // one) and the provider reads the bytes directly.
        audioUrl: z.string().url().max(4096).optional(),
        /**
         * `s3://` location of the same audio, for INTERNAL transports.
         *
         * Passed ALONGSIDE `audioUrl`, not instead of it: the caller does not know
         * which transport its alias resolves to, and the service picks whichever
         * field its adapter needs. An external provider fetches a presigned URL; an
         * internal one runs in this account under its own execution role and reads
         * the object itself, so presigning for it would mint a credential nobody
         * needs and put an expiry on a job that may be queued.
         *
         * DECLARING IT IS LOAD-BEARING, not documentation. Zod strips unknown keys,
         * so while this was absent the middleware's `audioS3Uri` was silently
         * discarded at the boundary and the internal adapter answered "needs
         * `audioS3Uri`" about a field the caller had in fact sent — the same failure
         * mode the note on `pipelineId` above describes.
         *
         * Spelled `audioS3Uri` rather than reusing `audioUri` below, which is the
         * separation/structure modes' name for the same kind of value. Two names for
         * one concept in one flat input object is a wart; it is left alone here
         * because the adapter, the middleware and their tests all already say
         * `audioS3Uri`, and renaming across three layers to fix a spelling is a
         * change with more risk than the tidiness is worth. Worth unifying when one
         * of those layers is being touched anyway.
         */
        audioS3Uri: z
            .string()
            .regex(/^s3:\/\/[^/]+\/.+/, 'audioS3Uri must be an s3://bucket/key URI')
            .max(2048)
            .optional(),
        /** ISO language hint; omit to let the provider auto-detect. */
        language: z.string().min(2).max(16).optional(),
        /** Translate to English instead of transcribing verbatim. */
        translate: z.boolean().optional(),
        /**
         * Ask the provider to label who is speaking (speaker diarization).
         *
         * Requestable, but NOT guaranteed: support is per-endpoint, and a
         * non-diarizing endpoint returns a good transcript with every speaker
         * null. The response reports `diarized` so a caller never has to guess
         * which happened.
         */
        diarize: z.boolean().optional(),
        /**
         * Hint for how many distinct speakers to expect (1-32).
         *
         * A hint, not a constraint — voice binding resolves recurring speakers
         * within an asset and must not be told the answer in advance. Bounded
         * because a provider given an absurd count returns absurd labels.
         */
        maxSpeakers: z.number().int().min(1).max(32).optional(),
        /**
         * Decoder beam width (`audio-transcribe`), m2cv6's `asr_cfg.beam_size`.
         *
         * MUST BE DECLARED OR IT DOES NOT ARRIVE — Zod strips unknown keys, and this is
         * the fifth field on this branch to need saying so after `audioS3Uri`, `text`,
         * `transcriptSpans` and `languageConfidence`.
         *
         * Bounded 1..5, which is exactly what m2cv6 validates, so a caller is not told a
         * different limit depending on which side rejects first. Absent means the model's
         * own default; the internal ONNX ASR's is 1 (greedy).
         */
        beamSize: z.number().int().min(1).max(5).optional(),
        /**
         * Prior text to condition the decoder on (`audio-transcribe`), m2cv6's
         * `asr_cfg.initial_prompt`. Its default there is `""`.
         *
         * For injecting domain vocabulary — names, jargon, spellings — that the decoder
         * would otherwise get consistently wrong. It is placed BEFORE the transcript
         * prompt, as prior text; it is not transcribed and does not appear in the output.
         *
         * Bounded because the prompt shares the decoder's positional budget with the
         * transcript: a prompt long enough to fill it leaves no room to transcribe.
         */
        initialPrompt: z.string().max(1000).optional(),
        // ── modes: 'audio-separate' / 'audio-structure' / AudioShake analysis ──
        // An S3 URI, NOT a fetchable URL: the in-account SageMaker endpoints read it
        // through their own execution role, and a full-length 44.1 kHz WAV analysis
        // master routinely outlives a presigned URL's life. AudioShake (separation and
        // 'audio-diarize' / 'audio-detect-music' / 'audio-identify-music') does fetch
        // the bytes itself, but the worker presigns this URI when it submits, so a
        // queued job never carries a link that can expire while it waits.
        audioUri: z
            .string()
            .regex(/^s3:\/\/[^/]+\/.+/, 'audioUri must be an s3://bucket/key URI')
            .max(2048)
            .optional(),
        /**
         * Regions of the audio to process.
         *
         * TWO CONTRACTS SHARE THIS FIELD, which is why every member is optional and the
         * per-mode layer decides what it requires:
         *
         * * `audio-separate` / `audio-structure` take MUSIC regions as asset-relative
         *   milliseconds (`startMs` / `endMs`). That is the cost control for long-form
         *   content: a 2-hour video with 12 minutes of music separates
         *   only those minutes. The serving wrapper crops to each region — with padding
         *   it applies itself — so the whole job stays ONE invocation and results come
         *   back keyed by asset-relative offset. Omitted means the whole file is one
         *   region.
         * * `audio-embed` takes UTTERANCES in seconds, each with an `id` so the returned
         *   voiceprints can be attributed back, and optionally `spans` instead of a
         *   single interval — which is how m2cv6's `embedding.exclude_overlap: true`
         *   cuts overlapped speech out of a sentence before embedding it.
         *
         * Bounded at 200 because the hint list rides the request payload, and a detector
         * emitting hundreds of regions on one asset is a detector fault (unsmoothed
         * windows), not a legitimate request.
         *
         * Declaring only the millisecond pair made `audio-embed` impossible to call:
         * Zod stripped `id`, `start`, `end` and `spans`, so every region arrived
         * carrying nothing the image could read and it raised "regions[0] needs numeric
         * start/end, or a spans list". `id` going missing was the quieter half — the
         * image falls back to the array index, so voiceprints would have been attributed
         * by position with no error at all.
         *
         * The refinement below still rejects a region that carries no usable time in
         * either contract, so "optional" does not mean "anything goes".
         */
        regions: z
            .array(
                z
                    .object({
                        /**
                         * Utterance id (`audio-embed`) — carried through to the result.
                         *
                         * String OR number: `voice-embed-submit` takes the id from the
                         * sentence it is embedding and falls back to the array index, and
                         * `split-sentences` numbers its sentences from zero — so a real
                         * request carries `id: 0`. Declaring this string-only rejected
                         * every voiceprint request with "Invalid request body", which
                         * names neither the field nor the type. The image passes the id
                         * through untouched (`region.get("id", index)`), so both are
                         * equally valid there.
                         */
                        id: z.union([z.string().min(1).max(256), z.number()]).optional(),
                        startMs: z.number().int().min(0).optional(),
                        endMs: z.number().int().min(1).optional(),
                        /** Seconds (`audio-embed`). */
                        start: z.number().min(0).optional(),
                        end: z.number().min(0).optional(),
                        /** `[[start, end], …]` in seconds, overlap already excised. */
                        spans: z.array(z.tuple([z.number(), z.number()])).optional(),
                    })
                    .refine(
                        (region) =>
                            (region.startMs !== undefined && region.endMs !== undefined) ||
                            (region.start !== undefined && region.end !== undefined) ||
                            (region.spans !== undefined && region.spans.length > 0),
                        {
                            message:
                                'a region needs startMs+endMs (milliseconds), start+end ' +
                                '(seconds), or a non-empty spans list',
                        },
                    ),
            )
            .max(200)
            .optional(),
        // ── mode: 'audio-separate' ────────────────────────────────────
        /**
         * The stems (separation targets) to produce.
         *
         * For AudioShake each id is an AudioShake catalog model id (`vocals`, `drums`,
         * `multi_voice`, …) and becomes one target of ONE task, so N stems are one upload
         * and one task rather than N. Each id is resolved as its own catalog row
         * (`audioshake/<id>`) and refused before anything is queued when it is missing,
         * gated, not a separation model or not allowed by the tenant's policy — see
         * `application/audioshake-targets.ts`. Absent means the referenced model is the
         * only target.
         *
         * The object form carries AudioShake's per-target options: `residual` also returns
         * what the target leaves out, and `numSpeakers` is a speaker-count hint that only
         * `multi_voice` takes. `.strict()`, so a misspelt option is refused rather than
         * stripped and silently not sent.
         *
         * The in-account SageMaker path ignores it: Demucs returns its own fixed stem set.
         *
         * Declared because Zod strips undeclared keys (see the note on `text` /
         * `transcript` below), and bounded at AudioShake's own 1..20 unique targets.
         */
        stems: z
            .array(
                z.union([
                    StemIdSchema,
                    z
                        .object({
                            id: StemIdSchema,
                            residual: z.boolean().optional(),
                            // AudioShake states only the minimum. The ceiling is ours, so
                            // one request cannot ask for an unbounded set of speaker tracks.
                            numSpeakers: z.number().int().min(1).max(32).optional(),
                        })
                        .strict(),
                ]),
            )
            .min(1)
            .max(20)
            .superRefine((stems, ctx) => {
                const seen = new Set<string>();
                stems.forEach((stem, index) => {
                    const id = typeof stem === 'string' ? stem : stem.id;
                    if (seen.has(id)) {
                        ctx.addIssue({
                            code: z.ZodIssueCode.custom,
                            path: [index],
                            message: `stems must be unique by id; '${id}' is listed more than once`,
                        });
                    }
                    seen.add(id);
                });
            })
            .optional(),
        /**
         * The audio format of every stem. WAV only for now: `stem-register` registers
         * each stem as `audio/wav`, so any other format would be stored under the wrong
         * media type.
         */
        outputFormat: z.enum(['wav']).optional(),
        // ── mode: 'audio-structure' ───────────────────────────────────
        /**
         * Separation manifest to reuse instead of demixing again.
         *
         * All-In-One runs Demucs internally. Demucs is the most expensive step in
         * the pipeline, so reusing the canonical stems is a v1 requirement rather
         * than an optimization — the wrapper places the referenced stems into the
         * model's demix cache layout.
         */
        stemsManifestUri: z
            .string()
            .regex(/^s3:\/\/[^/]+\/.+/, 'stemsManifestUri must be an s3://bucket/key URI')
            .max(2048)
            .optional(),
        // ── modes: 'text-segment' / 'audio-align' ─────────────────────
        //
        // THESE MUST BE DECLARED OR THEY DO NOT ARRIVE. Zod strips unknown keys, so an
        // undeclared field is discarded silently at this boundary and the worker then
        // rejects the request for missing the very thing the caller sent. That is not
        // hypothetical: `text-segment` shipped without `text` declared here and failed
        // every request with "mode 'text-segment' requires input.text" while the caller
        // was demonstrably sending it. Same defect class as `audioS3Uri`, which
        // `invoke.test.ts` already documents.
        /** The transcript to split into sentences (`text-segment`). */
        text: z.string().min(1).max(1_000_000).optional(),
        /**
         * The transcript to place in time (`audio-align`).
         *
         * Spelled `transcript` rather than reusing `text`: alignment consumes a
         * transcript ALONGSIDE audio, and one field serving both modes would make
         * "audio plus text" and "text alone" indistinguishable in a stored request.
         */
        transcript: z.string().min(1).max(1_000_000).optional(),
        /**
         * Per-span transcripts to align independently (`audio-align`), in seconds of
         * ASSET time: `[{start, end, transcript}, …]`.
         *
         * WHY THIS EXISTS. wav2vec2's self-attention is quadratic in frames, so a whole
         * podcast cannot be encoded in one pass — a 206 s asset was killed with
         * `Runtime.OutOfMemory` at the 10240 MB Lambda maximum. The image aligns each span
         * separately and offsets that span's word times into asset time, which is also what
         * Media2Cloud V6 does: it aligns the chunk it just transcribed, never the asset.
         *
         * NOT the same field as `regions[].spans`, which is `[[start, end], …]` time tuples
         * with no text. Named apart on purpose so one name means one shape.
         *
         * Absent means "align the whole buffer in one pass", which is the previously
         * measured path and stays the default for anything short enough to survive it.
         */
        transcriptSpans: z
            .array(
                z.object({
                    start: z.number().min(0),
                    end: z.number().min(0),
                    transcript: z.string().min(1).max(1_000_000),
                }),
            )
            .min(1)
            .max(500)
            .optional(),
        /** Sentence-boundary probability threshold (`text-segment`). */
        threshold: z.number().min(0).max(1).optional(),
        // ── mode: 'audio-embed' ───────────────────────────────────────
        /**
         * Minimum region duration to embed, in seconds (m2cv6's
         * `min_embedding_duration_sec`, 0.75).
         *
         * Optional, and absent must mean "take the image's default" rather than
         * "disable the floor" — which would spend a voiceprint on audio too short to
         * characterise a voice.
         */
        minDurationSec: z.number().min(0).max(60).optional(),
        // ── mode: 'audio-segment' ─────────────────────────────────────
        /** Sliding-window size and step, in seconds, and the batch size. */
        windowSeconds: z.number().min(0.1).max(60).optional(),
        stepSeconds: z.number().min(0.1).max(60).optional(),
        batchSize: z.number().int().min(1).max(256).optional(),
        /**
         * Segment only ``[startSec, endSec)`` of the audio, for a chunked fan-out.
         *
         * m2cv6's `StateFixedChunkingForVAD` cuts the asset into `fixed_chunk_size_secs`
         * (720) pieces and its `Map VAD processing` segments each one independently, so a
         * long asset never depends on a single VAD invocation finishing. This is that
         * crop.
         *
         * Both are OPTIONAL and absent means the whole file, which is the unchunked path
         * and stays byte-identical. `endSec` beyond the audio is clamped rather than
         * refused: the last chunk of a fan-out is shorter than the chunk size, and making
         * the caller know the exact duration to avoid an error would put a rounding
         * difference between the planner and the audio.
         */
        startSec: z.number().min(0).optional(),
        endSec: z.number().min(0).optional(),
        /**
         * Where to persist the raw logits, for parity diffing against m2cv6.
         *
         * The pipeline reads the run-length-encoded counts and never this, so it is
         * absent on a normal run.
         */
        outputUri: z
            .string()
            .regex(/^s3:\/\/[^/]+\/.+/, 'outputUri must be an s3://bucket/key URI')
            .max(2048)
            .optional(),
    }),
    prompt: PromptRefSchema.nullable().optional(),
    metadata: MetadataSchema.default({}),
});
export type InvokeRequest = z.infer<typeof InvokeRequestSchema>;

/**
 * `input.messages` and a prompt reference are mutually exclusive.
 *
 * A compiled prompt produces the entire message array from its IR, so anything
 * in `input.messages` is silently discarded. Left to a warning, a caller
 * migrating from v1 — where appending a turn to a prompt invocation worked — gets
 * a 200 whose content is nothing like what it sent. Rejecting is also the point
 * at which it is free: this fires before the prompt is fetched, before the
 * destination is resolved, and before a token is spent.
 *
 * Prior turns are not lost: they go in `prompt.history`, which the prompt's own
 * history policy governs, so a governed prompt keeps deciding how much history it
 * folds in rather than the caller deciding for it.
 */
export const CheckedInvokeRequestSchema = InvokeRequestSchema.superRefine((data, ctx) => {
    if (data.prompt && data.input.messages?.length) {
        ctx.addIssue({
            code: 'custom',
            path: ['input', 'messages'],
            message:
                "'input.messages' cannot be combined with a prompt reference — a compiled " +
                "prompt supplies its own messages. Put prior turns in 'prompt.history'.",
        });
    }
});

/**
 * `POST /models/rerank` — score candidate documents against a query.
 *
 * A cross-encoder pass, used by search to reorder an already-retrieved window. It returns SCORES, never a reordered list: the caller owns the ordering, because it
 * holds rows this service never sees — an unscored row, a diversity cap, a page boundary.
 * Returning a sorted list would make the caller reconstruct which of its rows each entry was.
 *
 * `documents` is capped at 100. The cap is the caller's rerank depth from the other side, and
 * cross-encoder cost grows with the pair count, so an uncapped request is one client able to
 * spend an unbounded amount of a SHARED service's budget in a single call.
 */
/**
 * POST /models/decide — the Strands Decider's typed classifier.
 *
 * Every field is DECLARED: Zod strips undeclared keys silently, so a question field
 * left out here would vanish before the model saw it. `criteria` is an object for
 * `choice` (option -> rubric), a list for `score` (ordered levels), optional for `noul`.
 */
const DecideQuestionSchema = z.discriminatedUnion('type', [
    z.object({
        type: z.literal('noul'),
        instructions: z.string().min(1).max(4000),
        criteria: z.record(z.enum(['true', 'false']), z.string().max(1000)).optional(),
    }),
    z.object({
        type: z.literal('choice'),
        instructions: z.string().min(1).max(4000),
        criteria: z.record(z.string().min(1).max(64), z.string().max(1000)).refine(
            (c) => Object.keys(c).length >= 2 && Object.keys(c).length <= 24,
            { message: 'a choice question needs 2..24 options' },
        ),
    }),
    z.object({
        type: z.literal('score'),
        instructions: z.string().min(1).max(4000),
        criteria: z.array(z.string().max(1000)).min(2).max(24),
    }),
]);

/**
 * POST /models/vision — classify images or detect objects in them.
 *
 * Images are S3 references under the caller's tenant prefix, read by the model function
 * under its own role (as `/decide`). `topK` applies to classification, `threshold` to
 * detection.
 */
export const VisionRequestSchema = z
    .object({
        model: ModelReferenceSchema,
        input: z
            .object({
                images: z
                    .array(z.string().regex(/^s3:\/\/[^/]+\/.+/, 'must be an s3://bucket/key URI').max(2048))
                    .min(1)
                    .max(8),
            })
            .strict(),
        options: z
            .object({
                topK: z.number().int().min(1).max(20).optional(),
                threshold: z.number().min(0).max(1).optional(),
            })
            .strict()
            .optional(),
        /**
         * Who is calling (pipeline / execution / node run). Declared because this
         * schema is `.strict()` and the pipeline node client adds `callerContext` to
         * every request body, as on the generation routes. The value is validated by
         * `readCallerAttribution`, not here. Vision is not held to the per-run cap.
         */
        callerContext: z.record(z.string(), z.unknown()).optional(),
    })
    .strict();
export type VisionRequest = z.infer<typeof VisionRequestSchema>;

export const DecideRequestSchema = z.object({
    model: ModelReferenceSchema,
    state: z.union([z.string().max(64_000), z.record(z.string(), z.unknown())]).optional(),
    /** S3 references to frames in the derived or pipeline bucket under the caller's tenant. */
    images: z.array(z.string().min(6).max(2048)).max(4).optional(),
    questions: z.record(z.string().min(1).max(64), DecideQuestionSchema).refine(
        (q) => Object.keys(q).length >= 1 && Object.keys(q).length <= 16,
        { message: 'between 1 and 16 questions' },
    ),
    metadata: z.record(z.string(), z.unknown()).optional(),
});
export type DecideRequest = z.infer<typeof DecideRequestSchema>;

export const RerankRequestSchema = z.object({
    model: ModelReferenceSchema,
    query: z.string().min(1).max(4096),
    documents: z.array(z.string().min(1).max(8192)).min(1).max(100),
});
export type RerankRequest = z.infer<typeof RerankRequestSchema>;

export const EmbedRequestSchema = z.object({
    model: ModelReferenceSchema,
    async: z.boolean().default(false),
    input: z.object({
        items: z
            .array(
                z.object({
                    id: z.string().min(1),
                    modality: z.enum(['text', 'image', 'video', 'audio']),
                    content: z.record(z.string(), z.unknown()),
                }),
            )
            .min(1),
    }),
    options: z
        .object({
            dimension: z.number().int().positive().optional(),
            normalize: z.boolean().optional(),
            /**
             * Preprocessing geometry for media embedding.
             *
             * A closed enum with no default, on purpose. `letterbox` is the geometry
             * every shot-comparison distance threshold was calibrated on; `crop` and
             * `stretch` produce valid-looking embeddings that silently de-calibrate
             * all of them. Defaulting it here would let a caller get the wrong
             * geometry by omission — so the route defaults it, once, with the
             * reasoning attached.
             */
            geometry: z.enum(['letterbox', 'crop', 'stretch']).optional(),
            /**
             * The model artifact version the caller expects to be served.
             *
             * Opt-in: a caller that does not care omits it. A caller that DOES care
             * — because it is writing into an index built from a specific artifact
             * — gets `MODEL_VERSION_MISMATCH` instead of a silent substitution.
             */
            modelVersion: z.string().min(1).optional(),
            /**
             * Which embedding families to produce (Marengo 3.0 `embeddingOption`).
             *
             * Omitted means "the model's own default", which for video is all three
             * of `visual` / `audio` / `transcription`. Deliberately NOT defaulted
             * here: this service narrowing the provider default is exactly the bug
             * being removed — `marengo-embed.ts` pinned video to
             * `['visual','audio']` and so suppressed the transcription family
             * entirely, with nothing in the request or response indicating a family
             * had been dropped.
             *
             * Only legal for `video` and `audio` input. Image and text return a
             * single embedding and the model rejects the field, so it is refused at
             * our boundary rather than surfaced as a Bedrock `oneOf` error naming
             * every branch of the request schema.
             */
            embeddingOptions: z.array(z.enum(['visual', 'audio', 'transcription'])).min(1).optional(),
            /**
             * Which scopes to return (Marengo 3.0 `embeddingScope`).
             *
             * One invocation can return BOTH per-clip and whole-asset vectors, and
             * the scope is echoed on every embedding — so granularity becomes
             * data-driven rather than inferred from whether timing happens to be
             * present. That inference is a real hazard: a clip vector whose timing
             * failed to parse would be classified as a whole-asset embedding and
             * land in the one index nobody would look in.
             */
            embeddingScopes: z.array(z.enum(['clip', 'asset'])).min(1).optional(),
            /**
             * How the model divides the media into clips (Marengo 3.0 `segmentation`).
             *
             * Requestable so `segmentation_method` can be recorded as FACT on every
             * stored vector rather than guessed at. That is what retired the
             * `model_native` taxonomy value: guessing was only necessary while the
             * request side was unavailable.
             *
             * `dynamic` is shot-boundary detection (the video default); `fixed` cuts
             * at a constant duration (the audio default, ~10 s). The two duration
             * bounds differ per method and are the model's, not ours.
             */
            segmentation: z
                .object({
                    method: z.enum(['dynamic', 'fixed']),
                    minDurationSec: z.number().int().min(1).max(5).optional(),
                    durationSec: z.number().int().min(1).max(10).optional(),
                })
                .optional(),
            /**
             * Request the cross-modal fused family (`embeddingType: fused_embedding`).
             *
             * A FOURTH family, returned as `embeddingOption: "fused"` and mapped to
             * representation `multimodal`. Requires at least two options for video,
             * and both `audio` and `transcription` for audio — validated at the
             * provider boundary where the option list is known.
             */
            fused: z.boolean().optional(),
        })
        .optional(),
    metadata: MetadataSchema.default({}),
});
export type EmbedRequest = z.infer<typeof EmbedRequestSchema>;

/**
 * Media a generation supplies to a compiled prompt: each entry
 * is the value of one of the prompt's media variables, by name, with the purpose
 * the prompt declared (`source`, `reference`, `first_frame`, …).
 */
export const GenerationMediaSchema = z
    .array(
        z
            .object({
                name: z.string().min(1).max(64),
                purpose: z.string().min(1).max(32).optional(),
                ref: MediaRefSchema,
            })
            .strict(),
    )
    .max(16);

/** A generation request names its text either inline (`input.prompt`) or by prompt reference. */
function checkGenerationPromptSource(
    data: { prompt?: unknown; input: { prompt?: string } },
    ctx: z.RefinementCtx,
): void {
    if (data.prompt && data.input.prompt) {
        ctx.addIssue({
            code: 'custom',
            path: ['input', 'prompt'],
            message: "'input.prompt' cannot be combined with a prompt reference — the compiled prompt supplies the text",
        });
    }
}

export const ImageGenerateRequestSchema = z
    .object({
        model: ModelReferenceSchema,
        /** A Prompt Service reference or inline prompt compiled for this generation. */
        prompt: PromptRefSchema.optional(),
        media: GenerationMediaSchema.optional(),
        input: z
            .object({
                prompt: z.string().min(1).max(10000).optional(),
                /**
                 * Source image for an image-TO-image endpoint.
                 *
                 * Every Stability model in the Bedrock catalog is image-to-image
                 * (remove-background, inpaint, erase-object, recolor, replace,
                 * outpaint, style-transfer, upscale, control-*), so without this
                 * field none of them could be expressed at all — the request
                 * validated, a job queued, and the source was silently absent.
                 * Same ref shape as an invoke media part: the Models Service
                 * resolves the asset itself.
                 */
                image: MediaRefSchema.optional(),
                /**
                 * The control image of a ControlNet model (edges, depth, pose...): a
                 * conditioning input like `image`, but the model still generates text-to-image.
                 * Only a self-hosted model installed with a ControlNet takes it, with
                 * `options.controlMode` (a Union ControlNet that has modes) and
                 * `options.controlnetConditioningScale`. Exclusive with `image`.
                 */
                controlImage: MediaRefSchema.optional(),
                /**
                 * The assets this generation DERIVES FROM, whether or not the
                 * model conditioned on them.
                 *
                 * Separate from `image` on purpose. `image` is a conditioning
                 * input: it exists only for image-to-image endpoints and carries
                 * bytes into the model. This is a *provenance claim* — it records
                 * what the result was made from even when the model never saw the
                 * pixels. That case is common and was previously unrecordable: an
                 * agent asked for a variation of an asset using a text-to-image
                 * model describes the asset first and generates from the
                 * description, so nothing in the request named the original and
                 * the save could not offer to link it.
                 *
                 * Plural because a generation legitimately has several sources —
                 * a composite of two images, or a prompt built by describing
                 * three. Capped at 8: the value round-trips through an S3 object
                 * tag (256 characters) on save, and 8 asset ids is what fits with
                 * room for the delimiters.
                 *
                 * An `image` ref naming an asset is provenance too, and callers
                 * need not repeat it here — readers take the union of the two.
                 */
                sourceAssetIds: z
                    .array(z.string().min(1).max(256))
                    .max(8)
                    .optional(),
                config: z
                    .object({
                        size: z.string().optional(),
                        quality: z.string().optional(),
                        style: z.string().optional(),
                    })
                    .optional(),
                /**
                 * Endpoint-specific fields, merged last by the adapter — the same
                 * escape hatch the audio schema already carries, and for the same
                 * reason: an allowlist makes every new endpoint a code change.
                 */
                options: z.record(z.string(), z.unknown()).optional(),
            })
            .strict(),
        metadata: MetadataSchema.default({}),
        /**
         * Wait for the job inline, up to 25 seconds, and answer with the finished
         * job instead of a bare job id.
         *
         * In the body rather than the query string because the agent gateway
         * reaches this route with a JSON body and translating an extra query
         * parameter is a surface that has already proved unreliable here.
         *
         * The point is one round trip: a caller that cannot sleep — an LLM agent —
         * otherwise has to submit, then collect, and it has no way to pause in
         * between.
         */
        waitSeconds: z.number().int().min(0).max(25).optional(),
        /**
         * Who is calling (pipeline / execution / node run), read by
         * `readCallerAttribution` so the job's ledger row names its caller.
         *
         * Declared because this schema is `.strict()`: the pipeline node client
         * (`medialake_node_core.models.ModelsClient`) adds `callerContext` to every
         * request body, and an undeclared key made every image-generation pipeline
         * step fail with "Invalid request body" (observed on a test deployment). The value is
         * validated by `readCallerAttribution`, not here.
         */
        callerContext: z.record(z.string(), z.unknown()).optional(),
    })
    .strict()
    .superRefine((data, ctx) => {
        checkGenerationPromptSource(data, ctx);
        if (!data.prompt && !data.input.prompt) {
            ctx.addIssue({
                code: 'custom',
                path: ['input', 'prompt'],
                message: 'one of input.prompt or a prompt reference is required',
            });
        }
    });
export type ImageGenerateRequest = z.infer<typeof ImageGenerateRequestSchema>;

/** A prompt box in source-image pixels; a `negative` box excludes a region. */
const SegmentBoxSchema = z
    .object({
        x: z.number().min(0),
        y: z.number().min(0),
        width: z.number().positive(),
        height: z.number().positive(),
        label: z.enum(['positive', 'negative']).optional(),
    })
    .strict();

/**
 * POST /models/segment — find and segment every instance of a concept in an image.
 *
 * Served by a self-hosted Segment Anything model (`sam-async`), asynchronously: the endpoint
 * scales from zero. Which prompts apply is the model's (`segmentation.prompts`): SAM 2 takes
 * boxes (one object each), points, or nothing (every object); SAM 3 a short text phrase, boxes,
 * or both. The job answers each instance's score, box and a PNG mask.
 */
export const SegmentRequestSchema = z
    .object({
        model: ModelReferenceSchema,
        input: z
            .object({
                image: MediaRefSchema,
                text: z.string().trim().min(1).max(200).optional(),
                boxes: z.array(SegmentBoxSchema).max(16).optional(),
                points: z
                    .array(
                        z
                            .object({
                                x: z.number().min(0),
                                y: z.number().min(0),
                                label: z.enum(['positive', 'negative']).optional(),
                            })
                            .strict(),
                    )
                    .max(32)
                    .optional(),
                options: z
                    .object({
                        threshold: z.number().min(0).max(1).optional(),
                        maskThreshold: z.number().min(0).max(1).optional(),
                        maxInstances: z.number().int().min(1).max(100).optional(),
                    })
                    .strict()
                    .optional(),
            })
            .strict(),
        metadata: MetadataSchema.default({}),
        waitSeconds: z.number().int().min(0).max(25).optional(),
        callerContext: z.record(z.string(), z.unknown()).optional(),
    })
    .strict();
export type SegmentRequest = z.infer<typeof SegmentRequestSchema>;

/**
 * POST /models/upscale — enlarge a video or an image.
 *
 * Served by a self-hosted SeedVR2 model (`seedvr-async`), asynchronously: the endpoint scales
 * from zero and a clip is minutes of GPU time. `task` picks the media: `video-upscale` takes
 * `video` and returns an MP4 (no audio); `image-upscale` takes `image` and returns a PNG. The
 * target is `options.resolution` (the short side in pixels) or `options.scale`, never both.
 * The model's own limits (`upscale.maxFrames`, `upscale.maxScale`) and the container's pixel and
 * byte limits apply; a request over them is a typed 422 or a failed job, never a silent crop.
 */
export const UpscaleRequestSchema = z
    .object({
        model: ModelReferenceSchema,
        input: z
            .object({
                task: z.enum(['video-upscale', 'image-upscale']),
                video: MediaRefSchema.optional(),
                image: MediaRefSchema.optional(),
                options: z
                    .object({
                        resolution: z.number().int().min(64).max(2160).optional(),
                        scale: z.number().min(1).max(4).optional(),
                        maxResolution: z.number().int().min(64).max(3840).optional(),
                        seed: z.number().int().min(0).max(4294967295).optional(),
                        colorFix: z.enum(['wavelet', 'adain', 'none']).optional(),
                    })
                    .strict()
                    .refine((o) => (o.resolution === undefined) !== (o.scale === undefined), {
                        message: 'give exactly one of options.resolution and options.scale',
                    }),
            })
            .strict(),
        metadata: MetadataSchema.default({}),
        waitSeconds: z.number().int().min(0).max(25).optional(),
        callerContext: z.record(z.string(), z.unknown()).optional(),
    })
    .strict();
export type UpscaleRequest = z.infer<typeof UpscaleRequestSchema>;

/**
 * `input.options` of a generate route, without the keys that set length or count.
 *
 * The adapter merges `options` over the body last, so `options.duration` would beat
 * the bounded `durationSeconds` and `options.num_*` would multiply the output. Both
 * are billed per unit, so they are dropped, not trusted.
 */
export const GenerationOptionsSchema = z
    .record(z.string(), z.unknown())
    .transform((options) =>
        Object.fromEntries(
            Object.entries(options).filter(([key]) => !/^(duration|num_)/i.test(key)),
        ),
    );

/**
 * POST /generate/audio — async audio generation (text-to-audio, text-to-speech).
 *
 * `durationSeconds` is bounded at 60. Audio and video families price per second
 * of OUTPUT, so an unbounded duration is an unbounded bill on a single request;
 * the ceiling makes the worst case knowable before the job is queued.
 */
export const AudioGenerateRequestSchema = z.object({
    model: ModelReferenceSchema,
    /** A Prompt Service reference or inline prompt compiled for this generation. */
    prompt: PromptRefSchema.optional(),
    media: GenerationMediaSchema.optional(),
    input: z.object({
        prompt: z.string().min(1).max(10000).optional(),
        durationSeconds: z.number().int().min(1).max(60).optional(),
        /**
         * The voice to speak with, for text-to-speech models that address one
         * (ElevenLabs takes it as a URL path segment).
         *
         * Optional, because only text-to-speech uses it — sound effects and music
         * take no voice — and ElevenLabs text-to-speech falls back to a documented
         * default voice when it is absent. Restricted to an identifier shape: it
         * becomes part of a provider URL path, so anything that could carry a `/`
         * or `..` is refused here rather than trusted to encoding downstream.
         * Ignored by providers whose endpoints take no voice.
         */
        voiceId: z
            .string()
            .regex(/^[A-Za-z0-9_-]{1,64}$/, 'Must be 1-64 letters, digits, underscores or hyphens')
            .optional(),
        /**
         * The assets this generation derives from. See the image schema; audio
         * derived from an asset (a narration of a document, a score for a clip)
         * has the same unrecordable-provenance problem.
         */
        sourceAssetIds: z
            .array(z.string().min(1).max(256))
            .max(8)
            .optional(),
        /**
         * Endpoint-specific fields, merged last by the adapter.
         *
         * fal has ~90 audio endpoints with divergent schemas (a voice id, a lyric
         * block, a reference clip). An allowlist would make every new endpoint a
         * code change, so the shared fields above stay honest defaults and the
         * caller may name its own.
         */
        options: GenerationOptionsSchema.optional(),
    }),
    metadata: MetadataSchema.default({}),
        /**
         * Wait for the job inline, up to 25 seconds. See the image schema for why
         * this is in the body rather than the query string.
         */
        waitSeconds: z.number().int().min(0).max(25).optional(),
}).superRefine((data, ctx) => {
    checkGenerationPromptSource(data, ctx);
    if (!data.prompt && !data.input.prompt) {
        ctx.addIssue({
            code: 'custom',
            path: ['input', 'prompt'],
            message: 'one of input.prompt or a prompt reference is required',
        });
    }
});
export type AudioGenerateRequest = z.infer<typeof AudioGenerateRequestSchema>;

/**
 * POST /generate/video — async video generation (text-to-video, image-to-video).
 *
 * `imageUrl` drives the image-to-video families, which are the cheaper half of
 * fal's video catalog and the ones a media platform actually wants: they animate
 * an asset the tenant already has rather than inventing one.
 */
export const VideoGenerateRequestSchema = z
    .object({
        model: ModelReferenceSchema,
        /** A Prompt Service reference or inline prompt compiled for this generation. */
        prompt: PromptRefSchema.optional(),
        media: GenerationMediaSchema.optional(),
        input: z.object({
            prompt: z.string().max(10000).optional(),
            /** HTTPS URL or `data:` URI for the first frame. */
            imageUrl: z.string().min(1).max(2_000_000).optional(),
            /**
             * A library asset (or URL) to use as the first frame.
             *
             * Separate from `imageUrl` because a provider that fetches media itself
             * cannot reach a Media Lake asset: its media URL is cookie-gated
             * CloudFront. The worker resolves this ref at dequeue, reads the bytes
             * with its own role, and hands them to the provider in the form it
             * accepts — for Higgsfield, an upload through its files API.
             */
            image: MediaRefSchema.optional(),
            durationSeconds: z.number().int().min(1).max(60).optional(),
            /**
             * The assets this generation derives from. See the image schema for
             * why this is separate from the conditioning input — and it matters
             * more here: a video's first frame arrives as `imageUrl`, a URL or
             * data URI, which does not name the asset it came from even when one
             * did. Without this field an animated asset had no recordable source.
             */
            sourceAssetIds: z
                .array(z.string().min(1).max(256))
                .max(8)
                .optional(),
            options: GenerationOptionsSchema.optional(),
        }),
        metadata: MetadataSchema.default({}),
        /**
         * Wait for the job inline, up to 25 seconds. See the image schema for why
         * this is in the body rather than the query string.
         */
        waitSeconds: z.number().int().min(0).max(25).optional(),
    })
    .superRefine((data, ctx) => {
        // A video endpoint needs something to work from. Queuing a job with
        // neither is a guaranteed provider 422 discovered minutes later by polling.
        checkGenerationPromptSource(data, ctx);
        if (!data.prompt && !data.input.prompt && !data.input.imageUrl && !data.input.image) {
            ctx.addIssue({
                code: 'custom',
                path: ['input'],
                message: 'one of input.prompt, input.imageUrl or input.image is required',
            });
        }
        if (data.input.imageUrl && data.input.image) {
            ctx.addIssue({
                code: 'custom',
                path: ['input', 'image'],
                message: 'give either input.imageUrl or input.image, not both',
            });
        }
    });
export type VideoGenerateRequest = z.infer<typeof VideoGenerateRequestSchema>;

export const BatchRequestSchema = z.object({
    model: ModelReferenceSchema,
    /**
     * Refused: the batch processor never compiled a prompt, so a batch that
     * named one ran every input without it. Until the processor renders each input
     * as the prompt's variables, a request that passes one is told so instead of
     * being run bare.
     */
    prompt: z
        .null()
        .optional()
        .refine((value) => value === null || value === undefined, {
            message: 'prompt is not supported on /models/batch; use /models/invoke per input',
        }),
    inputs: z.array(z.record(z.string(), z.unknown())).min(1).max(100),
    config: z
        .object({
            temperature: z.number().min(0).max(2).optional(),
            maxTokens: z.number().int().min(1).max(1000000).optional(),
        })
        .optional(),
    metadata: MetadataSchema.default({}),
});
export type BatchRequest = z.infer<typeof BatchRequestSchema>;

// ─── 3. CRUD Schemas ──────────────────────────────────────────────────

const ProviderTypeSchema = z.enum(PROVIDER_TYPE_VALUES);

const ModelStatusSchema = z.enum(['active', 'preview', 'deprecated', 'removed']);

// ── Alias CRUD (unified router/alias) ─────────────────────────────────

// `transcribe` is named for the transformation, not the output modality — see
// the Capability type in domain/models.ts for why speech-to-text cannot be
// classified as `chat`.
/**
 * Capabilities a TENANT may declare on an alias.
 *
 * `rerank` is here and `media-embedding` deliberately is not. A rerank model lives at a
 * provider — Cohere Rerank, Amazon Rerank — so pointing at one is exactly what an alias is
 * for. Media-embedding entries are seeded by the internal ONNX catalog sync and carry
 * contract terms (vector width, batch ceiling, artifact version) that no tenant supplies, so
 * an alias declaring it would advertise a contract with nothing behind it.
 */
const CapabilitySchema = z.enum([
    'chat',
    'embed',
    'image',
    'audio',
    'video',
    'transcribe',
    'rerank',
]);
/**
 * A capability to FILTER on. Wider than what an alias may declare: `vision`, `decide` and
 * `media-embedding` are declared by a model's own spec (`deriveCapabilities`), so a picker
 * or the catalog filter can ask for them even though no alias carries them.
 */
const CapabilityQuerySchema = z.enum([
    ...CapabilitySchema.options,
    'vision',
    'segment',
    'upscale',
    'decide',
    'media-embedding',
]);
const AliasStatusSchema = z.enum(['active', 'deprecated', 'removed']);

/** Thin pointer to a concrete provider model (hydrated from the synced catalog at resolve time). */
const ProviderModelPointerSchema = z.object({
    providerId: ProviderTypeSchema,
    providerModelId: z.string().min(1).max(256),
    region: z.string().min(1).max(64).optional(),
});

/** A single alias route: a target plus optional match conditions (absent ⇒ passthrough). */
const AliasRouteSchema = z.object({
    target: ProviderModelPointerSchema,
    conditions: RouteConditionsSchema.optional(),
    enabled: z.boolean().optional(),
});

/** Shared route-shape rule: single route = passthrough; multi-route requires unique numeric priorities. */
function checkAliasRoutes(
    routes: ReadonlyArray<{ conditions?: { priority?: number; weight?: number } }>,
    ctx: z.RefinementCtx,
    routingStrategy?: string,
): void {
    if (routes.length <= 1) return; // passthrough
    // A weighted alias needs a positive weight on at least one route; the
    // resolver treats a stored alias without one as corrupt and throws.
    if (
        routingStrategy === 'weighted' &&
        !routes.some((r) => (r.conditions?.weight ?? 0) > 0)
    ) {
        ctx.addIssue({
            code: 'custom',
            path: ['routes'],
            message: 'A weighted alias needs conditions.weight > 0 on at least one route',
        });
    }
    const seen = new Set<number>();
    routes.forEach((r, i) => {
        const priority = r.conditions?.priority;
        if (typeof priority !== 'number') {
            ctx.addIssue({
                code: 'custom',
                path: ['routes', i, 'conditions', 'priority'],
                message: 'Multi-route aliases require conditions.priority on every route',
            });
            return;
        }
        if (seen.has(priority)) {
            ctx.addIssue({
                code: 'custom',
                path: ['routes', i, 'conditions', 'priority'],
                message: `Duplicate route priority: ${priority}`,
            });
        }
        seen.add(priority);
    });
}

export const CreateAliasSchema = z
    .object({
        // Optional: derived from `displayName` (see `domain/stable-id.ts`) when
        // absent. Still accepted so a script or template can pin a known handle.
        // An empty string is "absent" too: a client clearing the field sends '',
        // and refusing that with a grammar error would be a riddle.
        aliasId: z.preprocess(blankToUndefined, ModelIdSchema.optional()),
        displayName: z.string().min(1).max(255),
        description: z.string().max(2000).default(''),
        capability: CapabilitySchema,
        routingStrategy: RoutingStrategySchema.default('rule_based'),
        routes: z.array(AliasRouteSchema).min(1).max(20),
        // `prefault`, not `default`: zod 4 returns a default unparsed, which would
        // skip RetryConfigSchema's own field defaults.
        retryConfig: RetryConfigSchema.prefault({}),
        tags: z.array(z.string().min(1).max(128)).max(50).default([]),
        teamId: z.string().min(1).max(128).nullable().default(null),
        enabled: z.boolean().default(true),
        /**
         * Save without fit-checking the prompts and nodes that follow this alias.
         * Recorded on the alias as `fitCheckSkippedBy` / `fitCheckSkippedAt`.
         */
        skipFitCheck: z.boolean().optional(),
    })
    .superRefine((data, ctx) => checkAliasRoutes(data.routes, ctx, data.routingStrategy));
export type CreateAliasInput = z.infer<typeof CreateAliasSchema>;

export const UpdateAliasSchema = z
    .object({
        displayName: z.string().min(1).max(255).optional(),
        description: z.string().max(2000).optional(),
        capability: CapabilitySchema.optional(),
        routingStrategy: RoutingStrategySchema.optional(),
        routes: z.array(AliasRouteSchema).min(1).max(20).optional(),
        retryConfig: RetryConfigSchema.optional(),
        tags: z.array(z.string().min(1).max(128)).max(50).optional(),
        teamId: z.string().min(1).max(128).nullable().optional(),
        enabled: z.boolean().optional(),
        status: AliasStatusSchema.optional(),
        /** Save a route change without the follower fit check; recorded. */
        skipFitCheck: z.boolean().optional(),
    })
    .superRefine((data, ctx) => {
        // Strategy-specific route checks need both halves; when only one is being
        // changed the route handler re-validates against the stored alias.
        if (data.routes) checkAliasRoutes(data.routes, ctx, data.routingStrategy);
        if (!Object.values(data).some((v) => v !== undefined)) {
            ctx.addIssue({ code: 'custom', path: [], message: 'At least one field must be provided' });
        }
    });
export type UpdateAliasInput = z.infer<typeof UpdateAliasSchema>;

/** Query for GET /selectable — capability-filtered union of aliases + provider models for pickers. */
export const SelectableQuerySchema = z.object({
    capability: CapabilityQuerySchema.optional(),
    pageSize: z.coerce.number().int().min(1).max(200).default(100),
});
export type SelectableQuery = z.infer<typeof SelectableQuerySchema>;

// ── Provider CRUD ─────────────────────────────────────────────────────

/**
 * A provider's id IS its type. Every consumer keys on the type name: the
 * invocation adapters `switch (resolvedModel.providerId)`, `ModelReferenceSchema`
 * only admits `PROVIDER_TYPE_VALUES` as a `providerId`, and the shipped template
 * library writes `"providerId": "bedrock"` and `"providerId": "twelvelabs"` into
 * pipeline bodies. A provider created under any other id could never be invoked or
 * named by a template, so the id is defaulted from the type and an explicit value
 * is accepted only when it agrees — refusing the mismatch at creation is the one
 * place it can still be explained.
 */
/** What an administrator may set of a Hugging Face provider's settings. */
export const HuggingFaceSettingsSchema = z
    .object({
        allowedDownstream: z.array(z.string()).default([]),
        allowedModels: z.array(z.string()).default([]),
        billingMode: z.enum(['personal', 'organization']).default('personal'),
        billTo: z.preprocess(blankToUndefined, z.string().max(128).optional()),
        acceptPosture: z.array(z.string().max(64)).max(16).optional(),
        useRecommended: z.number().int().min(1).optional(),
    })
    .strict();

/** A PATCH of the same fields: absent means unchanged, so nothing here has a default. */
export const HuggingFaceSettingsPatchSchema = z
    .object({
        allowedDownstream: z.array(z.string()).optional(),
        allowedModels: z.array(z.string()).optional(),
        billingMode: z.enum(['personal', 'organization']).optional(),
        /** `null` clears it (leaving organization mode). */
        billTo: z.preprocess(blankToUndefined, z.string().max(128).nullable().optional()),
        acceptPosture: z.array(z.string().max(64)).max(16).optional(),
        revokePosture: z.array(z.string().max(64)).max(16).optional(),
        useRecommended: z.number().int().min(1).optional(),
    })
    .strict();

export const CreateProviderSchema = z
    .object({
        providerId: z.preprocess(blankToUndefined, z.string().min(1).max(128).optional()),
        displayName: z.string().min(1).max(255),
        type: ProviderTypeSchema,
        credentialRef: z.string().max(512).default(''),
        config: z
            .object({
                region: z.string().optional(),
                autoSyncModels: z.boolean().default(false),
                huggingface: HuggingFaceSettingsSchema.optional(),
            })
            // `prefault`: parsed, so `autoSyncModels` gets its default (zod 4).
            .prefault({}),
    })
    .superRefine((data, ctx) => {
        if (data.providerId !== undefined && data.providerId !== data.type) {
            ctx.addIssue({
                code: 'custom',
                path: ['providerId'],
                message:
                    `providerId must equal the provider type ('${data.type}'): adapters, ` +
                    `model references and templates all address a provider by its type`,
            });
        }
    })
    .transform((data) => ({ ...data, providerId: data.providerId ?? data.type }));
export type CreateProviderInput = z.infer<typeof CreateProviderSchema>;

export const UpdateProviderSchema = z
    .object({
        displayName: z.string().min(1).max(255).optional(),
        credentialRef: z.string().max(512).optional(),
        config: z
            .object({
                region: z.string().optional(),
                autoSyncModels: z.boolean().optional(),
                /** Replaces the given fields of the Hugging Face settings; others are kept. */
                huggingface: HuggingFaceSettingsPatchSchema.optional(),
            })
            .optional(),
    })
    .refine((data: Record<string, unknown>) => Object.values(data).some((v) => v !== undefined), {
        message: 'At least one field must be provided',
    });
export type UpdateProviderInput = z.infer<typeof UpdateProviderSchema>;

// ── Policy CRUD ───────────────────────────────────────────────────────

export const UpdatePolicySchema = z.object({
    mode: z.enum(['allowlist', 'blocklist', 'open']),
    allowedModels: z.array(z.string().min(1)).default([]),
    blockedModels: z.array(z.string().min(1)).default([]),
    allowCustomModels: z.boolean().default(true),
    /**
     * Whether models the provider may train on are permitted.
     *
     * Defaults to FALSE, unlike every other field here, and unlike
     * `allowCustomModels` directly above. A PUT that omits it is read as declining,
     * so a client that does not send the field cannot grant permission for customer
     * prompts to become training data by saving an unrelated policy change.
     */
    allowTrainingEligibleModels: z.boolean().default(false),
    /**
     * Permit Bedrock calls through the global cross-Region inference profile, for
     * models that offer no profile inside the deployment's geography. Defaults to
     * `false`, and like `allowTrainingEligibleModels` a PATCH that omits it revokes
     * it: the field governs where customer media is processed.
     */
    allowGlobalCrossRegionInference: z.boolean().default(false),
    /**
     * Governance: refuse direct provider-model references so every invocation
     * goes through a named alias. Defaults to false — a workflow convention, not
     * a data-handling risk, so fail-open is right (contrast the field above).
     */
    requireNamedAlias: z.boolean().default(false),
    /**
     * Runtime models: where a call may run. Empty means anywhere; a PUT that
     * omits them clears the restriction, like every other field of this full replacement.
     */
    allowedLocations: z.array(z.string().min(1).max(64)).max(64).default([]),
    allowedJurisdictions: z.array(z.string().min(1).max(32)).max(32).default([]),
});
export type UpdatePolicyInput = z.infer<typeof UpdatePolicySchema>;

// ─── 4. Query Parameter Schemas ───────────────────────────────────────

export const SearchQuerySchema = z.object({
    q: z.string().max(500).optional(),
    status: ModelStatusSchema.optional(),
    capabilities: z.string().max(200).optional(), // comma-separated
    tags: z.string().max(500).optional(), // comma-separated
    provider_id: z.string().max(128).optional(),
    is_default: z
        .string()
        .transform((v: string) => v === 'true')
        .optional(),
    sort_by: z.enum(['updated_at', 'created_at', 'name']).default('updated_at'),
    sort_order: z.enum(['asc', 'desc']).default('desc'),
    cursor: z.string().max(1024).optional(),
    pageSize: z.coerce.number().int().min(1).max(100).default(20),
});
export type SearchQuery = z.infer<typeof SearchQuerySchema>;

export const ListJobsQuerySchema = z.object({
    status: z.enum(['queued', 'processing', 'succeeded', 'failed']).optional(),
    cursor: z.string().max(1024).optional(),
    pageSize: z.coerce.number().int().min(1).max(100).default(20),
});
export type ListJobsQuery = z.infer<typeof ListJobsQuerySchema>;

/**
 * Query for the provider-model catalog (global `GET /provider-models` and
 * per-provider `GET /providers/{id}/models`).
 *
 * Paged by `pageSize` (camelCase — what `createResourceHooks` sends).
 */
export const ProviderModelsQuerySchema = z
    .object({
        q: z.string().max(500).optional(),
        /** INFERENCE provider — the platform serving the model (bedrock, fal, …). */
        provider_id: z.string().max(128).optional(),
        /** MODEL provider — who publishes the model (Anthropic, Amazon, …). */
        model_provider: z.string().max(128).optional(),
        /**
         * Comma-separated {@link ModelStatusSchema} values.
         *
         * Validated per value rather than as a free string, so a typo like
         * `active,depreciated` is a 422 naming the bad value instead of a
         * silently-narrower result set the caller cannot explain.
         */
        status: z
            .string()
            .max(200)
            .optional()
            .refine(
                (raw) =>
                    raw === undefined ||
                    raw
                        .split(',')
                        .map((v) => v.trim())
                        .filter((v) => v !== '')
                        .every((v) => ModelStatusSchema.safeParse(v).success),
                {
                    message: `status must be a comma-separated list of: ${ModelStatusSchema.options.join(', ')}`,
                },
            ),
        input_modality: z.string().max(64).optional(),
        output_modality: z.string().max(64).optional(),
        capability: CapabilityQuerySchema.optional(),
        /**
         * Provider entitlement. `request_access` lists the gated rows;
         * `enabled` lists the rest, INCLUDING rows with no `access` at all — a
         * provider with no entitlement concept never writes it, and its models are
         * invocable as far as the provider is concerned.
         * An enum rather than a free string so a typo is a 422, not an empty list.
         */
        access: z
            .enum(['enabled', 'request_access'] as const satisfies readonly ModelAccess[])
            .optional(),
        streaming: z
            .enum(['true', 'false'])
            .transform((v) => v === 'true')
            .optional(),
        sort_by: z
            .enum(['name', 'provider_id', 'provider_name', 'status', 'last_synced_at'])
            .optional(),
        sort_order: z.enum(['asc', 'desc']).default('asc'),
        cursor: z.string().max(2048).optional(),
        pageSize: z.coerce.number().int().min(1).max(100).default(20),
    });
export type ProviderModelsQuery = z.infer<typeof ProviderModelsQuerySchema>;

// ── Model test / validation ───────────────────────────────────────────

/**
 * Test types supported by `POST /models/test`. Derived server-side from the
 * model's modalities when omitted.
 */
export const TestTypeSchema = z.enum([
    'chat',
    'multimodal',
    'embed',
    'transcribe',
    'video-analyze',
    'image-generate',
    /** Image-to-image editing (Stability upscale/inpaint/erase/…) — needs an input image. */
    'image-edit',
    /** Cohere rerank — query + documents. */
    'rerank',
    /** ElevenLabs text-to-speech / sound effects — short prompt, audio out. */
    'audio-generate',
]);
export type TestType = z.infer<typeof TestTypeSchema>;

/**
 * `POST /models/test` — direct, one-shot model validation.
 *
 * `media` carries a fetchable URL for input modalities beyond text (image /
 * video / audio / document). The frontend resolves an existing asset to a
 * presigned/signed URL (`POST /assets/{id}/resolve`) and passes it here, so
 * the service never needs to guess at bucket permissions. `assetId` is
 * carried for attribution/diagnostics only.
 */
export const TestModelRequestSchema = z.object({
    providerId: ProviderTypeSchema,
    providerModelId: z.string().min(1).max(256),
    region: z.string().min(1).max(64).optional(),
    testType: TestTypeSchema.optional(),
    /** Short text prompt; a safe default is used when omitted. */
    prompt: z.string().max(4000).optional(),
    maxTokens: z.number().int().min(1).max(2048).optional(),
    temperature: z.number().min(0).max(2).optional(),
    media: z
        .object({
            url: z.string().url().max(8192),
            mediaType: z.enum(['image', 'video', 'audio', 'document']),
            /** The Media Lake asset the URL was resolved from (diagnostics). */
            assetId: z.string().max(256).optional(),
            /**
             * The asset's underlying `s3://` location, when known.
             *
             * Some destinations read the bytes from S3 rather than over HTTP —
             * Bedrock-hosted Pegasus takes `mediaSource.s3Location` and cannot
             * fetch a presigned URL at all — so the caller passes both and the
             * route picks whichever the provider needs.
             */
            s3Uri: z.string().max(2048).optional(),
            /** Expected bucket owner account id for a cross-account S3 read. */
            bucketOwner: z.string().max(32).optional(),
        })
        .optional(),
});
export type TestModelRequest = z.infer<typeof TestModelRequestSchema>;
