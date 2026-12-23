/**
 * Domain interfaces and type definitions for the AI Model Service.
 *
 * Pure TypeScript — NO AWS SDK imports.
 * These are the domain types used throughout the service.
 * Zod schemas in api/models.ts handle validation; these are the
 * canonical interfaces for business logic.
 *
 */

// The canonical health vocabulary is a type-only import, so this module stays pure.
import type { HuggingFaceProviderConfig } from './huggingface.js';
import type { RemoteTask } from './huggingface-catalog.js';
import type { HealthBand } from '@medialake/utilities';
import type { GenerationSnapshot } from './provenance.js';

// ─── Enums / Union Types ──────────────────────────────────────────────

/** Lifecycle status of a logical model */
export type ModelStatus = 'active' | 'preview' | 'deprecated' | 'removed';

/**
 * Capabilities a model or router can support.
 *
 * `chat` / `embed` / `image` / `audio` / `video` name what a model PRODUCES.
 * `transcribe` is the deliberate exception: a speech-to-text model consumes
 * audio and produces text, so classifying it by output would file it under
 * `chat` alongside every LLM and make it unfindable in a capability-filtered
 * model picker. It is named for the transformation instead.
 *
 * `media-embedding` is the second such exception, and for the same reason
 * inverted: it consumes an image (or later a frame sequence) and produces a
 * vector. Its output is `embedding`, so classifying it by output would file it
 * under `embed` next to every text embedder — and `embed` carries a promise this
 * capability does not keep and vice versa. A text embedder takes a string in a
 * request body; a media embedder takes an S3 reference, caps its batch, can spill
 * its response to an artifact, and is invoked over a typed Lambda contract rather
 * than an OpenAI-compatible HTTP surface. Those are different contracts, so they
 * are different capabilities: the inline embed path can then admit `image` for
 * exactly the models that declare they can serve it, instead of admitting it for
 * everything that says `embed` and failing inside a provider SDK.
 */
export type Capability =
    | 'chat'
    | 'embed'
    | 'image'
    | 'audio'
    | 'video'
    | 'transcribe'
    | 'media-embedding'
    | 'rerank'
    | 'decide'
    /** Image classification and object detection: labels and boxes (`/vision`). */
    | 'vision'
    /** Instance segmentation from a text or box prompt: a mask per instance (`/segment`). */
    | 'segment'
    /** Video and image super-resolution on a self-hosted SeedVR2 model (`/upscale`). */
    | 'upscale';

/**
 * Supported inference provider types.
 *
 * `twelvelabs` is not an OpenAI-compatible chat provider: Pegasus takes a single
 * prompt string (or an array of segment definitions), named `media_sources`, and
 * per-definition time ranges, with no roles and no tool protocol. It is a
 * first-class provider type rather than a `custom` endpoint because the
 * destination profile and the IR translator both need to know its protocol shape
 * to gate and translate correctly.
 *
 * `aws-transcribe` is likewise first-class rather than `custom`: it authenticates
 * with the Lambda's own IAM identity (like `bedrock`, and unlike every key-based
 * provider), and it is submit-then-read rather than request/response, so both the
 * credential gate and the invocation path have to know which one they are holding.
 *
 * `meta` is first-class rather than `custom` even though its chat surface IS
 * OpenAI-compatible, for three reasons a `custom` endpoint cannot supply: it has a
 * known base URL (so no operator has to configure one), it publishes `GET
 * /v1/models` so the catalog can discover it, and it has published rate tiers so
 * invocations can be priced. Its speech-to-text is also its own protocol
 * (`/v1/asr/transcribe`), which the transcription dispatcher has to recognise.
 *
 * `higgsfield` is first-class rather than `custom` because it is neither
 * OpenAI-compatible nor request/response: it is an ASYNCHRONOUS image/video
 * generation API (`POST {endpoint}` returns a `request_id` and a `status_url`,
 * which the caller polls until a terminal state) reached over its own JSON schema
 * per endpoint at a known base URL (`https://api.higgsfield.ai`), and it
 * authenticates with `Authorization: Key <key_id>:<key_secret>` rather than a
 * bearer token. It publishes no list-models API — the catalog is curated in
 * `catalog-sync/sync-higgsfield.ts`. It exposes no rate API either, and its
 * per-model prices are credit-based on a human pricing page, so its models are
 * reported UNPRICED (the honest `PRICING_UNAVAILABLE` state) until an operator
 * override or a verified `domain/price-seed.ts` entry supplies a rate — the same
 * resolution order `meta` and the Stability seeds use. The media path is
 * `infra/higgsfield-media-adapter.ts`, mirroring the fal media adapter but
 * submit-then-poll rather than synchronous.
 *
 * `elevenlabs` is first-class rather than `custom` for the same reasons as `meta`
 * and `twelvelabs`: it has a known base URL (data-residency hosts aside, which the
 * credential's `endpoint` overrides), it authenticates with a bare `xi-api-key`
 * header rather than a bearer token, and each capability is its own endpoint —
 * `/v1/text-to-speech/{voice_id}`, `/v1/sound-generation`, `/v1/music` (audio out)
 * and `/v1/speech-to-text` (its own transcription protocol, which the transcription
 * dispatcher has to recognise). None of that is expressible as a `custom`
 * OpenAI-compatible endpoint, and the audio-generation worker and the catalog sync
 * both need the protocol shape to invoke and discover it.
 *
 * `audioshake` is first-class for the same reasons, plus one a `custom` endpoint
 * cannot express at all: its invocation is a multi-target ASYNCHRONOUS task. It has
 * a known base URL (`https://api.audioshake.ai`) and authenticates with a bare
 * `x-api-key` header. `POST /tasks` takes one media source and up to twenty model
 * targets, and each target carries its own status, outputs and credit cost, so one
 * request can partly succeed. `GET /models` lists the catalog with each account's
 * own access state and credits-per-minute rate, which is why rows carry `access`
 * and why the `credits` unit exists. It has no chat, embedding or image surface;
 * every model is reached only through the asynchronous audio modes
 * (`audio-separate`, `audio-transcribe`, `audio-align` and their siblings).
 *
 * Adding a member here is not enough. There is no exhaustive switch anywhere in
 * this service, so the compiler will not find the other sites: `ProviderTypeSchema`
 * and the inline enum in `api/models.ts`, `VALID_PROVIDER_TYPES` in
 * `domain/validation.ts`, and the mirrored union in
 * `frontend/src/features/ai/models/types.ts`.
 */
export type ProviderType =
    | 'bedrock'
    | 'fireworks'
    | 'fal'
    | 'meta'
    | 'twelvelabs'
    | 'higgsfield'
    | 'elevenlabs'
    | 'audioshake'
    | 'huggingface'
    | 'aws-transcribe'
    | 'custom'
    | 'internal';

/**
 * Whether the provider account may invoke a model it lists.
 *
 * `request_access` means the provider shows the model but has not entitled this
 * account to it (AudioShake's gated models). It is a provider-side state the admin
 * fixes in the provider's own console, which is why it is not folded into
 * `unsupportedReason` — that marks a gap in Media Lake, and the two send an admin
 * to different fixes. Absent on a row means `enabled`.
 */
export type ModelAccess = 'enabled' | 'request_access';

/**
 * What an admin does about a `request_access` row, wherever the refusal is reported
 * (the invoke and job error, the catalog's `testBlocked`). Stated once so the two
 * cannot drift into giving different instructions for the same state.
 */
export const MODEL_ACCESS_HINT =
    'Request access in the provider account, then run Sync models on the provider.';

/**
 * Providers that authenticate with the service's own IAM identity.
 *
 * These have no `credentialRef` and never will, so every credential gate has to
 * exempt them. Stating the set once keeps the invocation gates and the provider
 * CRUD validation from drifting apart — they did drift while this was spelled
 * `providerId !== 'bedrock'` in four places.
 */
const IAM_AUTH_PROVIDERS: ReadonlySet<string> = new Set<ProviderType>([
    'bedrock',
    'aws-transcribe',
]);

/** True when the provider authenticates via IAM and needs no stored credential. */
export function usesAwsIamAuth(providerId: string): boolean {
    return IAM_AUTH_PROVIDERS.has(providerId);
}

/**
 * Transports that authenticate with the service's own IAM identity.
 *
 * The provider id is the wrong discriminator for these. `internal` means two
 * unrelated things — an OpenAI-compatible HTTP endpoint that DOES carry a key, and
 * an in-account Lambda or SageMaker endpoint that never will — so exempting the
 * provider id would stop requiring a credential for the keyed case, and requiring
 * one breaks the IAM cases. The transport is what actually answers "does this call
 * carry a key".
 *
 * This is the same drift the `IAM_AUTH_PROVIDERS` docstring describes, one level
 * down, and it was not hypothetical: the first end-to-end audio invocation was
 * refused with "Provider 'internal' has no credentialRef configured" — a message
 * about a missing secret, for a transport that signs with SigV4.
 */
const IAM_AUTH_TRANSPORTS: ReadonlySet<ModelTransport> = new Set<ModelTransport>([
    'internal-lambda',
    'internal-sagemaker',
]);

/**
 * True when this resolved entry needs no stored credential — by provider OR transport.
 *
 * Prefer this to {@link usesAwsIamAuth} anywhere a resolved catalog entry is in hand;
 * the provider-only form remains for provider CRUD, which has no transport yet.
 */
export function needsNoStoredCredential(entry: {
    readonly providerId: string;
    readonly transport?: ModelTransport;
}): boolean {
    if (usesAwsIamAuth(entry.providerId)) return true;
    return entry.transport !== undefined && IAM_AUTH_TRANSPORTS.has(entry.transport);
}

/**
 * How a catalog entry is actually invoked, independent of its provider type.
 *
 * Introduced because `internal` had exactly one meaning — an OpenAI-compatible
 * HTTP endpoint (`createOpenAI({baseURL})`) — and the ONNX inference function is
 * not that. It takes an S3 frame list and returns image vectors over a typed JSON
 * contract; there is no chat-completions shape to wrap it in.
 *
 * The alternative was a new `ProviderType`, and it is worse: the provider answers
 * "whose model is this and how do we authenticate", while the transport answers
 * "how do we call it". A deployment can plausibly host both an internal text
 * endpoint and an internal Lambda, and forcing that distinction into
 * `ProviderType` would make the two mutually exclusive for no reason.
 *
 * `http-openai` is the default when a catalog entry says nothing, so every
 * existing entry keeps its current behaviour with no migration.
 */
export type ModelTransport = 'http-openai' | 'internal-lambda' | 'internal-sagemaker';

/**
 * Catalog facts a `media-embedding` entry must declare.
 *
 * These are contract terms, not hints, which is why they are required rather than
 * optional on an entry that carries the capability:
 *
 * - `vectorDim` is what a vector index has to be created with. A caller that
 *   counted the dimensions of a sample response would get it right for DINOv2 and
 *   wrong for the first model whose output width is not obvious.
 * - `inputMedia` is the concrete media type the function accepts. `image/jpeg`
 *   for now; naming it stops a caller sending PNG references to a decoder that
 *   only handles JPEG and reading the failure as a model problem.
 * - `maxBatch` is the per-call item cap. Published rather than hard-coded at the
 *   route so a future model with a different ceiling does not need a route change,
 *   and so a caller can window correctly without discovering the limit by
 *   rejection.
 * - `modelVersion` is the artifact version the entry serves. It is what makes
 *   `MODEL_VERSION_MISMATCH` possible, and therefore what makes the model-version
 *   equivalence gate enforceable at RUNTIME rather than only at acceptance time.
 */
export interface MediaEmbeddingSpec {
    vectorDim: number;
    inputMedia: string;
    maxBatch: number;
    modelVersion: string;
}

/**
 * Catalog facts an audio-analysis entry must declare (audio-intelligence A5).
 *
 * The same "declared rather than derived" pattern as {@link MediaEmbeddingSpec},
 * for the same reason: no modality list carries these terms. The internal registry
 * declares them for the models this deployment publishes to itself, and the
 * AudioShake sync declares them from the provider's own catalog. The presence of
 * this object marks an entry as an audio-analysis model — one that READS audio,
 * which is why `deriveCapabilities` gives it no generative `audio` capability.
 *
 * - `modelVersion` is the artifact/registry version the entry serves. It is what
 *   makes a result attributable to a specific reviewed pin, which is the whole
 *   basis of reprocessing by model version.
 * - `maxDurationSeconds` is the submit-time duration cap. Published rather than
 *   hard-coded at the caller because it differs per model (a serverless structure
 *   endpoint and a GPU separation endpoint have very different envelopes), and a
 *   duration-unbounded job on a scale-to-zero GPU endpoint is an unbounded bill.
 *   Optional because a third-party catalog publishes it only for some models:
 *   AudioShake states a limit for `multi_voice` and the lyric models and none for
 *   its stem models. Absent means no published duration cap, NOT unlimited — the
 *   provider's own input limits (AudioShake's 2 GB) still apply.
 * - `outputFormats` / `supportedLanguages` are what the provider says the model
 *   can return and transcribe, carried for display and request validation. Absent
 *   means the provider did not say.
 * - `mode` is the Media Lake invocation mode that reaches the model
 *   (`audio-separate`, `audio-transcribe`, …), for a provider whose models share
 *   one transport but return different result contracts. Absent for the internal
 *   registry, whose mode is fixed by its capability.
 */
export interface AudioAnalysisSpec {
    modelVersion: string;
    maxDurationSeconds?: number;
    outputFormats?: string[];
    supportedLanguages?: string[];
    mode?: string;
}

/**
 * What a speech (transcription/diarization) model can and cannot produce.
 *
 * The TypeScript mirror of the Python `SpeechCapabilities` dataclass in
 * `infra/constants/_services/audio_models.py`: CDK renders it (camelCase) into the
 * audio-model catalog, `sync-internal-audio.ts` parses it strictly onto the
 * `ProviderModel`, and the resolver carries it onto the `ResolvedModel` so a
 * capability the model LACKS can be refused with a typed 422 before any endpoint is
 * invoked rather than discovered in the output.
 *
 * Declared, not derived — like {@link MediaEmbeddingSpec} and {@link DecisionSpec}:
 * none of these terms appear in a provider's modality list. Present only on a
 * transcription/diarization entry; absent for the analysers (separation, structure),
 * whose registry `speech` is `None`.
 *
 * - `diarization: 'none'` is the case this descriptor exists to catch: a request
 *   asking such a model to diarize is a typed 422, not a transcript with every
 *   speaker null discovered after the fact.
 * - `maxSpeakers` is the ceiling of distinct speakers the model will label, or
 *   null for no fixed ceiling (MOSS imposes none).
 * - `maxSinglePassSeconds` is the longest audio the model is trusted to transcribe
 *   in ONE call (its training claim / context budget), or null if unbounded.
 *   Distinct from the submit-time `audioAnalysis.maxDurationSeconds` whole-asset
 *   cap: longer assets are windowed by the pipeline, one call per window.
 */
export interface SpeechCapabilitiesSpec {
    segmentTimestamps: boolean;
    wordTimestamps: boolean;
    diarization: 'none' | 'native' | 'separate';
    maxSpeakers: number | null;
    languages: string[];
    maxSinglePassSeconds: number | null;
}

/**
 * A decision model's declared contract — the Strands Decider (`decide` capability):
 * calibrated choice / score / yes-no answers over a text state and up to `maxImages`
 * images, read from S3 by the inference function. Declared, not derived, for the same
 * reason as `mediaEmbedding`: no modality field expresses "returns probabilities".
 */
export interface DecisionSpec {
    modelVersion: string;
    /** Images accepted per request (the engine's fixed limit; 4 for the Decider). */
    maxImages: number;
    /** Context window in tokens shared by the state, the images and the longest question. */
    maxLength: number;
}

/**
 * A vision model's declared contract (`vision` capability): the
 * task it answers and how many labels it knows. Declared, like `decision`: labels and
 * boxes are no modality any provider lists.
 */
/**
 * A declared segmentation model (SAM 2 or SAM 3 on `sam-async`). Present IS the `segment` capability:
 * masks are no modality any provider lists.
 */
export interface SegmentationSpec {
    task: 'image-segmentation';
    /** `sam2`: objects a box or points mark, or everything; `sam3`: every instance of a concept. */
    family: 'sam2' | 'sam3';
    prompts: Array<'text' | 'box' | 'point' | 'auto'>;
    maxInstances: number;
    modelVersion: string;
}

/**
 * A declared upscaling model (SeedVR2 on `seedvr-async`). Present IS the `upscale` capability:
 * an enlarged clip is no modality pair any provider lists.
 */
export interface UpscaleSpec {
    family: 'seedvr2';
    tasks: Array<'video-upscale' | 'image-upscale'>;
    /** The longest clip, in frames. */
    maxFrames: number;
    /** The largest enlargement factor. */
    maxScale: number;
    modelVersion: string;
}

export interface VisionSpec {
    task: 'image-classification' | 'object-detection';
    numLabels: number;
    modelVersion: string;
}

/** Routing strategy for routers */
/**
 * How a multi-route alias orders its candidates. See `route-selection.ts`.
 *  - `rule_based`        priority order (V1)
 *  - `cost_optimized`    cheapest synced rate first
 *  - `latency_optimized` fastest declared latency tier first
 *  - `weighted`          random draw by `conditions.weight` (A/B, canary)
 * Conditions filter eligibility under every strategy; the strategy only orders.
 */
export type RoutingStrategy = 'rule_based' | 'cost_optimized' | 'latency_optimized' | 'weighted';

/** Tenant model policy enforcement mode */
export type PolicyMode = 'allowlist' | 'blocklist' | 'open';

/** Async job lifecycle status */
export type JobStatus = 'queued' | 'processing' | 'succeeded' | 'failed';

// ─── Catalog Entities ─────────────────────────────────────────────────

/**
 * One media input a model accepts, by purpose.
 *
 * `min`/`max` bound how many items of that purpose ONE request may carry;
 * `inlineReference` says the model has an inline token for it (Kling `@Element1`,
 * Pegasus `<@name>`), otherwise the media is attached by purpose. Declared by the
 * curated catalogs and derived (with an override table) for the synced ones; a model
 * with no `mediaInputs` has UNKNOWN limits and the fit check reports `unchecked`.
 */
export interface ModelMediaInput {
    purpose: string;
    type: 'image' | 'video' | 'audio' | 'file';
    min: number;
    max: number;
    inlineReference?: boolean;
}

/**
 * Per-model capabilities. These used to live on
 * the provider PROFILE, which made every Bedrock model claim native structured
 * output and caching.
 */
export interface ModelCapabilities {
    structuredOutput?: boolean;
    /** Prompt caching, with the shortest prefix (tokens) a cache point may follow. */
    promptCaching?: { supported: boolean; minPrefixTokens?: number };
    toolUse?: boolean;
    reasoningEffort?: boolean;
    /** Neutral settings the model's endpoint accepts. */
    settings?: string[];
    mediaInputs?: ModelMediaInput[];
    /** Numeric ranges the fit check clamps to. */
    limits?: { maxOutputCount?: number; maxDurationSeconds?: number; maxTokens?: number };
}

export interface ModelMetadata {
    maxInputTokens?: number;
    maxOutputTokens?: number;
    family?: string;
    latencyTier?: 'fast' | 'standard' | 'slow';
    costTier?: 'low' | 'medium' | 'high';
    pricing?: ModelPricing;
    /** `async`: the model has no inline entry point for ANY modality (a SageMaker async endpoint). */
    invocationMode?: 'async';
    /** The vector width a text-embedding model returns (self-hosted rows publish it). */
    embeddingDimension?: number;
    /** Per-model capabilities and media limits (prompts v3). */
    capabilities?: ModelCapabilities;
}

/**
 * Which API produced a rate — or that an operator wrote it.
 *
 * Named per source rather than as a generic flag so a figure stays auditable:
 * "this came from the fal models API" and "a human overrode it" are different
 * claims, and the second is the one worth noticing when a total looks wrong.
 *
 * `operator-override` replaces the former `curated` label, which implied a rate
 * table this repository shipped. Nothing ships prices any more — every rate is
 * fetched from the provider that charges it.
 */
export type PricingSource =
    | 'operator-override'
    | 'aws-price-list'
    | 'fal-api'
    | 'fireworks-api'
    /**
     * A price stated in `domain/price-seed.ts` because the provider publishes it but
     * its rate API does not expose it. The weakest source — see that file for why it
     * exists and why it loses to every other one.
     */
    | 'repository-seed';

/**
 * A quantity a provider bills for.
 *
 * Tokens are the billing unit for exactly one modality. An image model bills per
 * image (or per megapixel, or per inference step), speech-to-text per second of
 * audio, a video model per second of video, text-to-speech per character, a rerank
 * model per query, and a GPU-time deployment per compute second — none of which a
 * token count can express. Cached prompt tokens are billed at their own rates and
 * are reported by the provider separately from input tokens. `credits` is a
 * provider's own currency (AudioShake reports the credits each task target cost),
 * priced by an operator-set USD rate per credit.
 *
 * See `domain/cost-units.ts` for which rate prices each unit, what a unit's rate
 * is quoted per, and why the set is this size.
 */
export type UsageUnit =
    | 'inputTokens'
    | 'outputTokens'
    | 'speechInputTokens'
    | 'speechOutputTokens'
    | 'cacheReadTokens'
    | 'cacheWriteTokens'
    | 'images'
    | 'megapixels'
    | 'inferenceSteps'
    | 'audioSeconds'
    | 'videoSeconds'
    | 'characters'
    | 'computeSeconds'
    | 'outputs'
    | 'requests'
    | 'credits';

/**
 * Measured billable quantities for one invocation attempt.
 *
 * Every field is optional and absent means NOT MEASURED, which is deliberately
 * distinct from zero: zero is a measurement ("no output tokens were produced"),
 * absent is the lack of one ("this provider told us nothing about images"). The
 * cost calculator needs the difference — a measured zero contributes nothing to a
 * total and needs no rate, while an unmeasured quantity is why a total can be
 * unknowable.
 *
 * Nothing is forced to zero to satisfy a schema. A transcription records seconds
 * of audio and NO token fields, rather than `inputTokens: 0` — which read as "this
 * consumed nothing" and let a token-priced model multiply it out to exactly $0.
 */
export interface UsageQuantities {
    inputTokens?: number;
    outputTokens?: number;
    /**
     * Prompt tokens carrying SPEECH, billed at their own rate.
     *
     * A speech-to-speech model tokenizes audio and text differently and AWS charges
     * accordingly — Nova Sonic's speech input is $0.0034 per 1K against $0.00006 for
     * text, a 57x difference. Counting both as `inputTokens` would price a
     * conversation at whichever rate happened to be stored, so they are separate
     * quantities rather than one total.
     */
    speechInputTokens?: number;
    /** Completion tokens carrying SPEECH. See {@link speechInputTokens}. */
    speechOutputTokens?: number;
    /** Prompt tokens served from the provider's cache, billed at the cache rate. */
    cacheReadTokens?: number;
    /** Prompt tokens written into the provider's cache, billed at a premium. */
    cacheWriteTokens?: number;
    /** Images generated, transformed, or embedded. */
    images?: number;
    /** Megapixels of image output, for endpoints priced by area rather than count. */
    megapixels?: number;
    /** Diffusion steps, for endpoints priced per step (Fireworks SDXL family). */
    inferenceSteps?: number;
    /** Seconds of audio transcribed, embedded, or generated. */
    audioSeconds?: number;
    /** Seconds of video generated, analyzed, or embedded. */
    videoSeconds?: number;
    /** Characters of input text, for text-to-speech. */
    characters?: number;
    /** Seconds of provider compute, for GPU-time-billed deployments. */
    computeSeconds?: number;
    /**
     * Artifacts produced, for endpoints priced per OUTPUT rather than per image or
     * per second — fal states these as `generations` and `audios`. One generated
     * audio clip is one output; so is one background-removed image.
     */
    outputs?: number;
    /** Billable calls, for per-query (rerank) or flat-fee endpoints. */
    requests?: number;
    /**
     * Provider credits consumed, as the provider itself reported them (AudioShake
     * states a `cost` per task target, already rounded up to whole minutes at the
     * account's negotiated rate). Recorded rather than recomputed from seconds,
     * because the provider's rounding and rate are what the bill uses.
     */
    credits?: number;
}

/**
 * The rates for one set of billing conditions.
 *
 * Every rate is optional, because a model carries rates only for what it bills:
 * an image model has no token rate, and 0 is not a stand-in for that — it reads as
 * "tokens are free", which `get-rates` would then serve to another domain to pin
 * onto a cost fact. An absent rate is what makes cost resolve as unknown instead.
 */
export interface RateCard {
    /** Per-1K-token rates. */
    inputPer1kTokens?: number;
    outputPer1kTokens?: number;
    /**
     * Per 1K SPEECH tokens, which a speech-to-speech model is billed separately for.
     * Nova Sonic charges 57x more for speech input than text input, so one token rate
     * cannot stand for both.
     */
    speechInputPer1kTokens?: number;
    speechOutputPer1kTokens?: number;
    /** Cache-read / cache-write token rates (~0.1x and ~1.25x of input). */
    cacheReadPer1kTokens?: number;
    cacheWritePer1kTokens?: number;
    /** USD per image generated, transformed, or embedded. */
    perImage?: number;
    /** USD per megapixel of image output (fal FLUX family). */
    perMegapixel?: number;
    /** USD per diffusion step (Fireworks SDXL family). */
    perInferenceStep?: number;
    /**
     * USD per SECOND of audio / video, even where the provider quotes per minute
     * (Transcribe, Marengo, Pegasus all do). Stored in the unit the invocation
     * measures so pricing is one multiplication; divide a per-minute quote by 60.
     */
    perAudioSecond?: number;
    perVideoSecond?: number;
    /** USD per 1,000 characters of text-to-speech input. */
    per1kCharacters?: number;
    /** USD per second of provider compute (GPU-time deployments). */
    perComputeSecond?: number;
    /** USD per produced artifact, where a provider prices per generation. */
    perOutput?: number;
    /** USD per 1,000 billable calls (Cohere Rerank is quoted this way). */
    per1kRequests?: number;
    /**
     * USD per provider CREDIT — a provider-specific currency, not a quantity of
     * work. AudioShake bills every task target in credits and publishes no USD rate
     * (credit prices are negotiated per account), so this is only ever set by an
     * operator override; until it is, a credits-billed invocation is reported as
     * unknown rather than free. A credit is the provider's own, so credits are
     * never summed across providers — only the USD they price to is.
     */
    perCredit?: number;
}

export interface ModelPricing extends RateCard {
    currency: string;
    /**
     * Rate tables for a BILLING MODE, keyed by mode name, each overriding the base
     * card field by field.
     *
     * A mode is known from the request and changes the rate without changing the
     * quantity: batch inference is the same tokens at half the on-demand rate. A
     * mode is STRICT — if the model has no table for the mode an invocation ran
     * under, its cost is unknown rather than approximated, because pricing a batch
     * job from the on-demand table reports double the truth.
     *
     * Conventional name: `batch`.
     */
    variants?: Record<string, RateCard>;
    /**
     * Rate tables for an OUTPUT TIER, keyed by tier name.
     *
     * A tier also changes the rate without changing the quantity — Titan Image and
     * Nova Canvas price the same "1 image" by resolution and quality — but unlike a
     * mode it is BEST-EFFORT: plenty of endpoints charge one rate for every tier,
     * so an absent tier table means the base rate is the answer, not that the cost
     * is unknown.
     *
     * Conventional names: `standard-1024x1024`, `premium-1024x1024`.
     */
    tiers?: Record<string, RateCard>;
    /** How this rate was resolved (curated override vs AWS Price List). */
    source?: PricingSource;
    /**
     * ISO-8601 timestamp marking when this rate became the catalog's current
     * price. This is the point-in-time anchor: it only advances when the rate
     * actually changes (catalog sync skips writes when the rate is unchanged).
     */
    effectiveFrom?: string;
    /** AWS Price List `effectiveDate` for the underlying rate (provenance). */
    priceListEffectiveDate?: string;
    /** AWS Price List dataset `version` for the underlying rate (provenance). */
    priceListVersion?: string;
    /**
     * The AWS region this rate was resolved FOR.
     *
     * Bedrock rates are per-region, and a region-scoped override can make two
     * regions genuinely differ even where AWS publishes one price. The catalog
     * row, however, is keyed `PROVIDER_MODEL#{provider}#{modelId}` with no region
     * — so it holds exactly one rate per model, and a multi-region sync leaves
     * whichever region ran last. Recording the region here is what lets a reader
     * tell "this is the eu-west-1 rate" from "this is the rate", instead of
     * serving one region's price as though it were another's.
     *
     * `'*'` means the rate is region-agnostic (a wildcard override or seed).
     */
    region: string;
}

export interface DeprecationInfo {
    effectiveDate: string;
    reason: string;
    migrationTarget: string | null;
}

/** Rule-based selection conditions on an alias route (absent ⇒ passthrough). */
export interface RouteConditions {
    priority: number;
    /**
     * Share of traffic under the `weighted` strategy, relative to the other
     * routes' weights (70 and 30 split 70/30; so do 7 and 3). Ignored by every
     * other strategy. Zero or absent means the route is never drawn first but
     * remains a failover target.
     */
    weight?: number;
    maxInputTokensLt?: number;
    tenantIdIn?: string[];
    latencyTier?: 'fast' | 'standard' | 'slow';
    costTierMax?: 'low' | 'medium' | 'high';
    tags?: string[];
}

export interface RetryConfig {
    maxRetries: number;
    backoffMultiplier: number;
    initialDelayMs: number;
}

// ─── Unified Alias model (router/alias unification) ───────────────────
//
// An Alias is the single user-created, named model reference that replaces
// the former LogicalModel (alias, 1 model) and LogicalRouter (N models) split.
//   - routes.length === 1 && no conditions  ⇒ PASSTHROUGH (no rule evaluation)
//   - routes.length  >  1                    ⇒ ROUTING (rule_based, priority order)
// A route target is a THIN POINTER to a synced ProviderModel; capabilities,
// pricing, and lifecycle status are hydrated from that ProviderModel at resolve
// time (the ProviderModel owns availability; the alias owns only `enabled`).

/** Thin pointer to a concrete provider model; hydrated from the catalog at resolve time. */
export interface ProviderModelPointer {
    providerId: ProviderType;
    providerModelId: string;
    /** Optional; falls back to the provider's default region when omitted. */
    region?: string;
}

/** A single route within an alias. Absent/empty `conditions` ⇒ passthrough (always matches). */
export interface Route {
    target: ProviderModelPointer;
    conditions?: RouteConditions;
    enabled?: boolean;
}

/** Unified named model reference (passthrough when single-target, routing when multi-target). */
export interface Alias {
    aliasId: string;
    type: 'alias';
    tenantId: string;
    displayName: string;
    description: string;
    /** Single capability/modality; all routes must resolve to a model that supports it. */
    capability: Capability;
    routingStrategy: RoutingStrategy;
    routes: Route[];
    retryConfig: RetryConfig;
    /** Operational status of the alias itself (NOT model availability). */
    status: 'active' | 'deprecated' | 'removed';
    enabled: boolean;
    teamId: string | null;
    tags: string[];
    createdBy: string;
    createdAt: string;
    updatedAt: string;
    version: number;
    /**
     * A platform alias seeded for every tenant: re-pointable,
     * never deletable or disableable. Shipped prompts recommend these ids.
     */
    builtIn?: boolean;
    /**
     * `not_ready` while the built-in alias's default target is absent from the
     * tenant's catalog; the fit check reports `cannot_run` with `readinessReason`
     * until the model appears and a sync re-points it.
     */
    readiness?: 'ready' | 'not_ready';
    readinessReason?: string;
    /** Who saved a route change without the follower fit check, and when. */
    fitCheckSkippedBy?: string;
    fitCheckSkippedAt?: string;
}

/**
 * An invoke target: either a named alias, or a direct provider-model reference
 * (no stored alias required — still catalog-resolved so policy + pricing apply).
 */
export type ModelReference =
    | { aliasId: string }
    | { providerId: ProviderType; providerModelId: string; region?: string };

/** Provenance of a resolved model — which selection mode produced it. */
export type ResolvedSource =
    | { kind: 'alias'; aliasId: string; routeIndex: number }
    | { kind: 'direct' };

/** Provider configuration */
export interface Provider {
    providerId: string;
    tenantId: string;
    displayName: string;
    type: ProviderType;
    status: 'active' | 'inactive';
    credentialRef: string;
    config: ProviderConfig;
    /**
     * Canonical health band. Replaces a local `healthy | degraded | unhealthy` union
     * whose only divergence from the contract was spelling `error` as `unhealthy` —
     * and whose absence of `unknown` meant a provider that had never been health
     * checked had to be recorded as one of the three, all of which are claims.
     */
    healthBand: HealthBand;
    lastHealthCheck: string | null;
    lastSyncedAt: string | null;
    modelCount: number;
    autoPopulated: boolean;
    createdBy: string;
    createdAt: string;
    updatedAt: string;
    version: number;
}

/** What a Hugging Face catalog row pins. */
export interface HuggingFaceRowSpec {
    /** Hub repository, `owner/name`. */
    repo: string;
    /** The one downstream this row is served by; never `auto` or a policy suffix. */
    downstream: string;
    /** The downstream's model id from the Hub mapping (`fal-ai/flux/schnell`). */
    mappedId: string;
    task: RemoteTask;
    /** `reviewed`/`tested` from the shipped list, `unreviewed` for an admin addition. */
    trust: 'tested' | 'reviewed' | 'unreviewed';
    /** SPDX id, or `other:<name>`, or null when the card states none. */
    license: string | null;
}

export interface ProviderConfig {
    region?: string;
    autoSyncModels: boolean;
    /** Hugging Face only: downstream and model allowlists, billing and the last token check. */
    huggingface?: HuggingFaceProviderConfig;
}

/** Raw provider model auto-discovered during catalog sync */
/** {@link ProviderModel.selfHosted}: a runtime model's provenance and serving facts. */
export interface SelfHostedSpec {
    version: string;
    trust: 'tested' | 'reviewed' | 'unreviewed' | null;
    trustEvidence: Record<string, unknown> | null;
    locations: string[];
    profile: string | null;
    /** Hub installations only. */
    huggingface?: {
        repo: string;
        revision: string;
        variant: string;
        adminImport: boolean;
        gated: boolean;
    };
}

export interface ProviderModel {
    providerId: string;
    tenantId: string;
    providerModelId: string;
    modelName: string;
    providerName: string;
    region: string;
    inputModalities: string[];
    outputModalities: string[];
    responseStreamingSupported: boolean;
    inferenceTypesSupported: string[];
    /**
     * The system-defined cross-Region inference profiles Bedrock offers for this model
     * in `inferenceProfileRegion`, discovered by the catalog sync.
     *
     * Recorded rather than derived because the prefix is not a function of the
     * Region: TwelveLabs Pegasus 1.5 has a `us.` profile from the US Regions and only
     * a `global.` one from eu-west-1. Flat strings, not a nested map, so the sync's
     * change detection cannot read a key-order difference as a change. See
     * `domain/inference-profile.ts`.
     */
    geoInferenceProfileId?: string;
    globalInferenceProfileId?: string;
    /** The Region the profile ids above were discovered in; present when discovery ran. */
    inferenceProfileRegion?: string;
    status: ModelStatus;
    lastSyncedAt: string;
    /** Optional pricing populated by sync where available; enables cost on alias/direct refs. */
    pricing?: ModelPricing;
    /** Optional curated metadata (token limits, tiers) populated by sync where available. */
    metadata?: ModelMetadata;
    /**
     * How this entry is invoked. Absent means `http-openai`.
     */
    transport?: ModelTransport;
    /**
     * Media-embedding contract terms, present exactly on entries the
     * platform seeds for that capability.
     *
     * This is the one capability that is **declared rather than derived**, and the
     * reason is that its defining facts do not exist in any provider's modality
     * list: no sync reports a vector width, a batch ceiling or a model artifact
     * version. Deriving `media-embedding` from "non-text input + embedding output"
     * would have caught TwelveLabs Marengo too — an async-only family with none of
     * these terms — and the resulting entry would advertise a contract it cannot
     * honour. So the presence of this object IS the capability.
     */
    mediaEmbedding?: MediaEmbeddingSpec;

    /**
     * Audio-analysis contract terms (audio-intelligence A5).
     *
     * Declared, not derived — the presence of this object marks the entry as an
     * audio-analysis model, mirroring `mediaEmbedding`. Deriving it from
     * "audio input + metadata output" would also catch a transcription model,
     * whose contract is entirely different.
     */
    audioAnalysis?: AudioAnalysisSpec;
    /**
     * Speech-capability descriptor (self-hosted speech models).
     *
     * Declared, not derived — present exactly on a transcription/diarization entry the
     * internal audio registry renders it for. Parsed strictly from the catalog by
     * `sync-internal-audio.ts`; a third-party audio provider does not publish it.
     */
    speech?: SpeechCapabilitiesSpec;
    /** Declared `decide` capability — present IS the capability (see `DecisionSpec`). */
    decision?: DecisionSpec;
    /** Declared `vision` capability — present IS the capability (see `VisionSpec`). */
    vision?: VisionSpec;
    /** Declared `segment` capability — present IS the capability (see `SegmentationSpec`). */
    segmentation?: SegmentationSpec;
    /** Declared `upscale` capability — present IS the capability (see `UpscaleSpec`). */
    upscale?: UpscaleSpec;

    /**
     * True when the provider reserves the right to train on the prompts and
     * completions sent to this entry.
     *
     * Declared, not derived, for the same reason as `mediaEmbedding` above: no
     * provider reports this in any modality, capability or pricing field. It is a
     * term of the commercial tier, and the only signal Meta gives is a suffix on
     * the model id — `muse-spark-1.3` versus `muse-spark-1.3-contributor`.
     *
     * It is a separate field rather than a `metadata` entry because it is the one
     * catalog fact that is ENFORCED (see `validateModelPolicy`). Burying a term
     * that governs where customer prompts end up inside a curated-metadata bag
     * would make it look advisory.
     *
     * Absent means "not known to train", which is the correct reading for every
     * provider that publishes no such tier. It does NOT mean "verified not to
     * train" — that distinction is why the policy default fails closed rather
     * than treating absence as a guarantee.
     */
    trainsOnInput?: boolean;

    /**
     * Hugging Face rows only: the (Hub model, downstream) pair this row pins and the
     * downstream's own model id, stored so invocation never asks the Hub.
     */
    huggingface?: HuggingFaceRowSpec;
    /**
     * Self-hosted (`internal`) runtime rows only: where the weights came from, the version
     * now served, its trust mark and evidence, and the serving locations. The row's
     * `providerModelId` stays the same across upgrades and new Deployments.
     */
    selfHosted?: SelfHostedSpec;

    /**
     * Why this service cannot invoke the entry, when it cannot.
     *
     * Catalog discovery registers EVERYTHING a provider lists, so that visibility is
     * complete and access is decided by tenant policy rather than by what a sync
     * happened to keep. Some listed models, though, sit behind a surface this service
     * does not speak — a WebSocket-only realtime model, a speech-to-speech voice
     * changer — and would fail at the provider with a message about request shape.
     * The presence of this string marks them: they stay in the catalog, are left out
     * of the selectable pickers, and are refused at resolution with this reason.
     *
     * Absent means invocable. Declared by the sync, never derived at read time.
     */
    unsupportedReason?: string;

    /**
     * Whether the provider account is entitled to invoke this model.
     *
     * Distinct from `unsupportedReason`, which says Media Lake cannot call the model.
     * This says the PROVIDER will not, for this account, until the admin requests
     * access in the provider's own console and re-syncs. Kept apart so the catalog
     * and the refusal send the admin to the right fix. A gated row stays listed (so
     * an admin can see what the account could have), is disabled in pickers, and is
     * refused at resolution with `MODEL_ACCESS_REQUIRED`.
     *
     * Absent means `enabled`: a provider with no entitlement concept never writes
     * it. Re-read on every sync, so a grant lands on the next Sync now.
     */
    access?: ModelAccess;
    /** The provider's own grouping (AudioShake: `instrumentStemSeparation`, …). */
    category?: string;
    /** The provider's one-line description of the model. */
    description?: string;
    /**
     * Provider credits charged per minute of input, as the provider's catalog
     * states it for this account. For display and pre-submit estimates only: the
     * charge itself is priced from the credits a job reports (`UsageUnit`
     * `credits`) at `RateCard.perCredit`.
     */
    creditsPerMinute?: number;
}

/** Tenant-scoped model access policy */
export interface ModelPolicy {
    tenantId: string;
    mode: PolicyMode;
    allowedModels: string[];
    blockedModels: string[];
    allowCustomModels: boolean;
    /**
     * Whether this tenant permits models that the provider may train on
     * (`ProviderModel.trainsOnInput`).
     *
     * Deliberately NOT expressible as a glob in `blockedModels`. A tenant could
     * write `meta/*-contributor` today and it would work, but it would be a
     * standing bet that every such tier — from every provider, forever — happens
     * to advertise itself in its model id. This asks the catalog what a model
     * does instead of pattern-matching what it is called. Written `false` by
     * default; see `trainingEligibilityAllowed`.
     */
    allowTrainingEligibleModels: boolean;
    /**
     * Whether this tenant permits Bedrock calls routed through the GLOBAL cross-Region
     * inference profile, which may process a request in any commercial AWS Region.
     *
     * Only consulted for a model that has no profile inside the deployment's own
     * geography (TwelveLabs Pegasus 1.5 from eu-west-1, for example); a model with a
     * geographic profile always uses it. Written `false` by default, for the same
     * reason as training eligibility: it governs where customer media is processed.
     */
    allowGlobalCrossRegionInference: boolean;
    /**
     * Governance: when true, invocations must go through a NAMED ALIAS; a direct
     * `{providerId, providerModelId}` reference is refused even if the model
     * itself would pass the allow/block lists.
     *
     * This exists for tenants who want the alias layer to be the only place a
     * model choice is made — so swapping a model is one alias edit, not a hunt
     * through every workflow that named it directly. Absent reads as `false`:
     * unlike training eligibility, refusing direct references is a workflow
     * convention, not a data-handling risk, so the fail-open default is correct.
     */
    requireNamedAlias?: boolean;
    /**
     * Runtime models only: the location IDs a call may run in. Absent
     * or empty allows every location; a model whose Deployments are all elsewhere is refused
     * with `MODEL_LOCATION_REFUSED`.
     */
    allowedLocations?: string[];
    /** Runtime models only: the jurisdictions a call may run in (for example `EU`). */
    allowedJurisdictions?: string[];
    updatedBy: string;
    updatedAt: string;
}

/** Budget configuration (data model stored from V1; enforcement comes later) */
export interface BudgetConfig {
    tenantId: string;
    enabled: boolean;
    limits: BudgetLimits;
    updatedBy: string;
    updatedAt: string;
}

export interface BudgetLimits {
    tenant: { monthlyCostLimit: number | null; dailyCostLimit: number | null; alertThresholdPercent: number };
    perUser: { monthlyCostLimit: number | null };
    perTeam: { monthlyCostLimit: number | null };
}

// ─── Request / Response Types ─────────────────────────────────────────

export interface InvokeResponse {
    output: {
        messages: Message[];
        toolCalls: ToolCall[];
    };
    usage: UsageQuantities;
    cost: CostResult;
    provider: { id: string; modelId: string; region: string };
    diagnostics: {
        invocationId: string;
        resolvedModelId: string;
        aliasId: string | null;
        routeIndex: number | null;
        latencyMs: number;
        retryCount: number;
    };
    /**
     * What was called, as it was at the moment of the call (provenance contract
     * `generationContribution` minus the writer-only parts). The SDK copies this
     * onto the written value; nothing downstream looks the names up again.
     */
    generation: GenerationSnapshot;
}

export type EmbedModality = 'text' | 'image' | 'video' | 'audio';

export interface EmbedItem {
    id: string;
    modality: EmbedModality;
    content: Record<string, unknown>;
}

export interface EmbedResponse {
    embeddings: EmbeddingResult[];
    provider: { id: string; modelId: string; region: string };
    /**
     * `units` is the number of input items; `estimatedCostUsd` is NULL when the
     * cost is not knowable — the provider reported no billable quantity, or the
     * model has no rate for the one it did report. It was previously coerced to
     * `0`, which told the caller a large embedding job was free rather than
     * unpriced.
     */
    usage: { units: number; estimatedCostUsd: number | null };
    diagnostics: { invocationId: string; latencyMs: number };
}

/**
 * One embedding produced for one input item — or for one *clip* of one input
 * item.
 *
 * A clip model (TwelveLabs Marengo on video or audio) returns many vectors for
 * a single request item, so `id` is NOT unique in a clip response and the
 * caller cannot use it as a storage key. `metadata.scope` says which case a
 * result is: `whole` means one vector for the whole item and `id` identifies it
 * uniquely; `clip` means the vector covers `[startMs, endMs)` of the item and
 * only the `(id, startMs, endMs)` triple is unique. Collapsing the two would
 * make a video's 1,200 segment vectors overwrite each other at the first store.
 */
export interface EmbeddingResult {
    id: string;
    vector: number[];
    metadata: EmbeddingMetadata;
}

export interface EmbeddingMetadata {
    /** Vector dimensionality, as returned by the provider. */
    dim: number;
    /** Whether this vector covers the whole item or one clip of it. */
    scope?: 'whole' | 'clip';
    /** Clip start offset in milliseconds (`scope: 'clip'` only). */
    startMs?: number;
    /** Clip end offset in milliseconds (`scope: 'clip'` only). */
    endMs?: number;
    /** Which modality the provider actually embedded (Marengo reports this). */
    embeddingOption?: string;
}

export interface AsyncJobResponse {
    jobId: string;
    status: JobStatus;
    statusUrl: string;
    estimatedCompletionSeconds?: number;
}

// ─── Supporting Types ─────────────────────────────────────────────────

export interface Message {
    role: 'system' | 'user' | 'assistant';
    content: string | MessageContent[];
}

export type MessageContent = TextContent | MediaContent;

export interface TextContent {
    type: 'text';
    text: string;
}

export interface MediaContent {
    type: 'media';
    mediaType: 'image' | 'video' | 'audio' | 'document';
    ref: MediaRef;
}

export interface MediaRef {
    kind: 's3' | 'url' | 'asset';
    bucket?: string;
    key?: string;
    url?: string;
    /** Media Lake asset id — resolved server-side to a signed URL ('asset' kind). */
    assetId?: string;
    /**
     * Ordered representation-purpose preference for the resolve ('asset' kind).
     * Defaults per modality when omitted; the Asset Service validates entries
     * against the purpose registry, so a typo fails loudly rather than matching
     * nothing.
     */
    accepts?: string[];
}

export interface Tool {
    name: string;
    description: string;
    argumentsSchema: Record<string, unknown>;
}

export interface ToolCall {
    id: string;
    name: string;
    arguments: Record<string, unknown>;
}

/**
 * A reference to a Prompt Service prompt to compile for this invocation.
 *
 * `promptRef` names a published prompt by id or slug plus ONE of `range` (`^2`),
 * `label` or an exact `version`; none means the newest major. `draft: true`
 * compiles the draft (playground; the Prompts service checks the person's edit
 * permission). `inline` is content a pipeline node carries instead of a catalog
 * reference. `variables` are the values; media values are asset references
 * or URLs, never bytes. An async job pins the resolved `version` INSIDE this
 * object at enqueue.
 */
export interface PromptRef {
    type: 'prompt_service';
    promptRef?: {
        promptId: string;
        range?: string;
        label?: string;
        version?: string;
        draft?: boolean;
    };
    /** Inline prompt content in the Prompts API shape (camelCase). */
    inline?: Record<string, unknown>;
    variables: Record<string, unknown>;
}

export interface RequestMetadata {
    traceId?: string;
    pipelineStep?: string;
    agentId?: string;
    userId?: string;
    /** Pipeline correlation; the transcribe path also derives its idempotency
     *  key from `executionId` + `instanceId`. Kept in step with
     *  `MetadataSchema` in `api/models.ts`. */
    pipelineId?: string;
    executionId?: string;
    nodeId?: string;
    instanceId?: string;
}

/** Resolved model ready for invocation, hydrated from the synced ProviderModel.
 *  `source` records how it was resolved (alias route vs direct reference);
 *  `credentials` are attached by the invoke flow for non-Bedrock providers. */
export interface ResolvedModel {
    modelId: string;
    type: 'model';
    tenantId: string;
    providerId: ProviderType;
    providerModelId: string;
    region: string;
    displayName: string;
    description: string;
    capabilities: Capability[];
    /**
     * Synced input/output modalities, carried through from the ProviderModel.
     *
     * `capabilities` is a lossy summary of these (several modality pairs collapse
     * to `chat`), and the destination profile needs the raw pair to decide
     * whether this model can accept a video part at all. Re-reading the catalog
     * entry at gate time would be a second DynamoDB call for facts already in
     * hand.
     */
    inputModalities: string[];
    outputModalities: string[];
    supportsStreaming: boolean;
    supportsAsyncJobs: boolean;
    /**
     * Bedrock inference types the model supports (e.g. `ON_DEMAND`,
     * `INFERENCE_PROFILE`), carried from the synced catalog. The Bedrock
     * adapter uses this to decide whether the bare foundation-model id must be
     * mapped to a regional system-defined inference-profile id at invoke time.
     */
    inferenceTypesSupported?: string[];
    /** Carried from the catalog entry; see `ProviderModel.geoInferenceProfileId`. */
    geoInferenceProfileId?: string;
    /** Carried from the catalog entry; see `ProviderModel.globalInferenceProfileId`. */
    globalInferenceProfileId?: string;
    /** Carried from the catalog entry; see `ProviderModel.inferenceProfileRegion`. */
    inferenceProfileRegion?: string;
    /**
     * How this entry is invoked. Absent means `http-openai`.
     */
    transport?: ModelTransport;
    /**
     * Present exactly when `capabilities` includes `media-embedding`. Carried on
     * the resolved model rather than re-read at invoke time for the same reason
     * `inputModalities` is: the route needs it for the batch cap and the version
     * check, and a second catalog read for facts already in hand is a latency
     * cost on every embed call.
     */
    mediaEmbedding?: MediaEmbeddingSpec;
    /** Audio-analysis contract terms, present exactly when the entry declares them. */
    audioAnalysis?: AudioAnalysisSpec;
    /**
     * Speech-capability descriptor, carried from the catalog entry so the invoke path
     * can refuse an unsupported capability (`diarize` against `diarization: 'none'`)
     * with a typed 422 from facts already in hand. See `SpeechCapabilitiesSpec`.
     */
    speech?: SpeechCapabilitiesSpec;
    /** Declared `decide` capability — present IS the capability (see `DecisionSpec`). */
    decision?: DecisionSpec;
    vision?: VisionSpec;
    segmentation?: SegmentationSpec;
    /** Declared `upscale` capability — present IS the capability (see `UpscaleSpec`). */
    upscale?: UpscaleSpec;
    /** Hugging Face rows: the pinned (model, downstream) pair from the catalog. */
    huggingface?: HuggingFaceRowSpec;
    /**
     * Carried from the catalog entry so the policy gate can refuse a
     * training-eligible model without a second read. See
     * `ProviderModel.trainsOnInput`.
     */
    trainsOnInput?: boolean;
    /** Carried from the catalog entry; see `ProviderModel.unsupportedReason`. */
    unsupportedReason?: string;
    /** Carried from the catalog entry; see `ProviderModel.access`. Absent means enabled. */
    access?: ModelAccess;
    status: ModelStatus;
    tags: string[];
    metadata: ModelMetadata;
    deprecation: DeprecationInfo | null;
    createdBy: string;
    createdAt: string;
    updatedAt: string;
    version: number;
    credentials?: ProviderCredentials;
    source?: ResolvedSource;
}

export interface ProviderCredentials {
    apiKey?: string;
    endpoint?: string;
}

// ─── Transcription (OpenTimelineIO-normalized) ────────────────────────

/**
 * An OpenTimelineIO `RationalTime`: a time is `value / rate` seconds.
 *
 * Kept rational rather than collapsed to a float so a transcript can be
 * expressed on the timebase it was measured against and stay exact under
 * frame-rate arithmetic downstream.
 */
export interface RationalTime {
    value: number;
    rate: number;
}

/**
 * An OpenTimelineIO `TimeRange`: start plus DURATION — never an end time.
 *
 * This mirrors the Asset Service's `SegmentRange` invariant exactly, so a
 * transcript segment can be handed to the segment plane without re-shaping.
 */
export interface TimeRange {
    startTime: RationalTime;
    duration: RationalTime;
}

/** One timed cue of a transcript, carrying an OTIO time range. */
export interface TranscriptSegment {
    timeRange: TimeRange;
    text: string;
    /** Provider speaker label when the model diarizes; null otherwise. */
    speaker: string | null;
    /** Provider confidence in [0,1] when reported; null otherwise. */
    confidence: number | null;
    /**
     * Per-word decoder probability, when the provider reports one.
     *
     * ABSENT rather than empty for a provider that does not, on the same reasoning
     * `quality` is absent: a consumer must be able to tell "this decoder reports no
     * per-word score" from "it scored every word at zero". Media2Cloud V6 publishes this
     * per word and derives every sentence's `confidence` from the mean of them, so a
     * pipeline that drops it here cannot produce a sentence confidence at all — which is
     * exactly how every sentence this pipeline emitted came to carry 0.0.
     */
    words?: TranscriptWord[];
    /**
     * `unavailable` when the decoder produced no score for any word of this segment
     * (an empty word alignment). ABSENT otherwise. Distinguishes "no score was measured"
     * from a decoder that reports no per-word scores at all, so a consumer can show
     * "no confidence" for the segment instead of a number.
     */
    wordProbabilities?: 'unavailable';
}

/** One decoded word and the decoder's confidence in it. */
export interface TranscriptWord {
    word: string;
    /** Geometric-mean token probability in [0,1] over the tokens forming this word. */
    probability: number;
    /**
     * Where the word is spoken, in seconds from the start of the media, when the
     * provider times words. Present on every word of a cue or on none of them.
     *
     * What lets a consumer that transcribed a padded window keep exactly the words
     * the window owns: a cue straddling the window's edge is cut at a word, rather
     * than kept whole by one window and transcribed again by the next.
     */
    start?: number;
    end?: number;
}

/**
 * Decoder-reported quality signals for one transcription.
 *
 * Reported, never enforced: a low score or a `probableLoop` verdict does not
 * discard a transcript, it labels one. That matters most for sung audio, where
 * repeated lines are both a decode-loop signature AND an ordinary lyric.
 *
 * Only providers that expose decoder internals populate this — the internal
 * Whisper runner does. `quality` is therefore ABSENT rather than null-filled for
 * providers that do not, so a consumer can tell "this provider does not measure
 * quality" from "it measured and found nothing".
 */
export interface TranscriptionQuality {
    /**
     * Per-token geometric-mean probability in [0,1] (`exp(avgLogprob)`).
     *
     * Null when the decoder reported no logprobs, and published as null rather
     * than as 0: a caller thresholding on this must not read a missing
     * measurement as a bad one.
     */
    score: number | null;
    /** Mean token log-probability, null when the decoder did not report it. */
    avgLogprob: number | null;
    /** Probability the audio is non-speech, null when not reported. */
    noSpeechProb: number | null;
    /** gzip compression ratio of the text — high means repetitive. */
    compressionRatio: number;
    /** The loop verdict derived from `compressionRatio`. */
    probableLoop: boolean;
    /** Segments whose word timings were estimated (empty alignment); when reported. */
    wordTimingsEstimatedSegments?: number;
    /** Segments with no decoder score for any word; when reported. */
    wordProbabilitiesUnavailableSegments?: number;
}

/**
 * Provider-agnostic transcription result.
 *
 * Every speech-to-text provider is normalized to this shape inside the Models
 * Service, so a pipeline node never learns a provider's response format and
 * adding a provider does not change any node.
 */
export interface TranscriptionResult {
    /** Full transcript text, provider-supplied or joined from the segments. */
    text: string;
    /**
     * Seconds of compute the transport BILLED for this transcription, when it is one
     * this deployment pays for by time (the internal Lambda transport: Lambda's own
     * billed duration). Absent for providers that bill per audio second.
     */
    computeSeconds?: number;
    /** BCP-47-ish language code the provider reported, when it reported one. */
    language: string | null;
    /**
     * How sure the provider was about `language`, when it DETECTED one.
     *
     * Absent when the caller supplied the language, because there is nothing to be
     * confident about and a 1.0 would be this service asserting the caller was right.
     * Absent also when a provider detects but reports no probability.
     *
     * Optional rather than `number | null` for the same reason `quality` is: absent means
     * "no detection happened or none was reported", where an explicit null would claim one
     * happened and produced nothing. That distinction is not academic — the native
     * diarization document published `language_confidence: 0.0` for the whole port against
     * Media2Cloud V6's 0.9999, which reads as "the language is almost certainly wrong",
     * purely because a default filled the field in.
     */
    languageConfidence?: number;
    /** How the language was detected, when it was. */
    languageDetection?: {
        /** e.g. `whisper_majority_vote`. */
        method: string;
        /** How many audio probes voted. */
        probesUsed: number;
    };
    segments: TranscriptSegment[];
    /** Audio duration in seconds derived from the last segment, when known. */
    durationSeconds: number | null;
    /** Decoder quality signals, when the provider reports them. */
    quality?: TranscriptionQuality | null;
    /**
     * Whether the caller asked for speaker diarization.
     *
     * Reported back rather than assumed, because whether it HAPPENS depends on the
     * resolved model: the chunk-shaped endpoints (wizper and the Whisper family)
     * report no speaker at all, while the word-shaped ElevenLabs family carries
     * `speaker_id`. Neither the request nor the catalog says which you got.
     */
    diarizationRequested?: boolean;
    /**
     * Whether any segment actually carries a speaker label.
     *
     * The pair `{diarizationRequested: true, diarized: false}` is the case worth
     * naming: the provider accepted the request and returned a perfectly good
     * transcript in which every speaker is null. A voice-identity pipeline reading
     * that finds zero speakers and does nothing, which without this flag looks
     * exactly like an asset with no speech.
     */
    diarized?: boolean;
}

/**
 * Why an amount is not known.
 *
 * Four distinct causes, kept apart because they send a reader to different fixes:
 * add pricing for the model, add a rate for the unit it actually bills, find out
 * why the provider reported no quantity, or fix a misread response.
 */
export type CostUnknownReason =
    | 'PRICING_UNAVAILABLE'
    | 'UNPRICED_UNIT'
    | 'USAGE_UNAVAILABLE'
    | 'USAGE_INVALID';

export interface CostResult {
    totalCost: number | null;
    currency: string;
    reason?: CostUnknownReason;
    /**
     * The rate applied to EVERY unit that contributed, keyed by unit.
     *
     * The complete point-in-time snapshot, persisted on the invocation record so
     * each cost is self-describing and verifiable after the catalog's rate later
     * changes. A total that cannot be traced back to the rates behind it is a
     * number nobody can defend when it disagrees with the bill.
     */
    appliedRates?: Partial<Record<UsageUnit, number>>;
    /**
     * Units that were measured, or declared billable, but could not be priced —
     * present when `totalCost` is null. Naming them turns "cost unknown" into a
     * fixable gap: a token-priced row asked to explain 90 seconds of audio.
     */
    unpricedUnits?: UsageUnit[];
    /**
     * Units that were measured but that this model does not bill on, so they were
     * recorded and NOT charged.
     *
     * Distinct from `unpricedUnits`, which means the amount is unknown. An image
     * endpoint priced per image still records the megapixels of its output; reporting
     * them here says "the total ignores these" rather than leaving a reader to infer
     * it from the absence of a rate.
     */
    unratedUnits?: UsageUnit[];
    /**
     * Which rate table was applied (`on-demand`, `batch`). Persisted because the
     * same quantity under a different billing mode is a different charge, so a
     * total cannot be checked without knowing which mode was used.
     */
    variant?: string;
    /**
     * Which output tier's rate was applied, when the model prices tiers separately.
     * Absent means the base rate was used — either no tier was named, or the model
     * charges one rate for every tier.
     */
    tier?: string;
    pricingSource?: PricingSource;
    /** AWS Price List `effectiveDate` of the rate that was applied. */
    pricingEffectiveDate?: string;
}

export interface RequestContext {
    tenantId: string;
    userId: string;
    correlationId: string;
    estimatedInputTokens?: number;
    tags?: string[];
    requiredLatencyTier?: 'fast' | 'standard' | 'slow';
    /**
     * The person behind the call, forwarded on the signed models→prompts compile as
     * `X-On-Behalf-Of-User` / `-Permissions` so the Prompts service checks THEIR
     * permission (a draft compile needs edit permission; a Run needs
     * `prompts:execute`). Absent for a pipeline run, which has no person.
     */
    onBehalfOf?: { userId: string; permissions: readonly string[] };
    /**
     * Why the model is being run: how the execution is recorded. `test` and
     * the playground never enter usage rollups.
     */
    executionSource?: ExecutionSource;
}

/** Origin of a prompt execution. */
export type ExecutionSource = 'pipeline' | 'models_service' | 'agent' | 'chat' | 'test';
