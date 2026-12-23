/**
 * Destination capability profiles and the four gates.
 *
 * The Prompt Service says what a prompt REQUIRES; this module says what a
 * destination CAN DO, and refuses the pairings that cannot work. Doing it here —
 * before a single provider byte is written — is the whole point of the v2 split:
 * a prompt that needs role separation must not be silently flattened into one
 * blob for a destination that has no roles, and a prompt that needs twelve full
 * video passes must not quietly bill for them.
 *
 * A profile is derived from the resolved catalog entry, not hardcoded per model.
 * Two sources feed it:
 *
 *   - the PROVIDER's protocol shape (does the API have a role concept? tool
 *     schemas? named media sources?) — a static table, because it is a property
 *     of the wire format and changes only when a provider ships a new API;
 *   - the MODEL's synced facts (modalities, streaming) — dynamic, because the
 *     catalog sync is the only thing that knows them.
 *
 * Pure TypeScript — NO AWS SDK imports.
 *
 */

import { isBedrockPegasus } from './bedrock-families.js';
import type { ProviderType, ResolvedModel } from './models.js';
import { checkFit, type FitOptions, type FitResult } from './prompt-fit.js';
import type { CompileResult, PromptNeeds } from './prompt-ir.js';

/**
 * How the Models service enforces an output schema on a destination. A MODELS-side vocabulary: the prompt only says `strict` or not.
 *
 *   - `native_structured_output` — the provider constrains decoding to the schema
 *   - `native_tool_schema` — the schema is a single forced tool
 *   - `prompt_instructed` — the schema is asked for in the prompt body
 *   - `post_hoc_validate` — `prompt_instructed` plus validation and one repair retry
 *   - `segment_definition_array` — Pegasus: the definitions ARE the request
 */
export type EnforcementMode =
    | 'native_structured_output'
    | 'native_tool_schema'
    | 'prompt_instructed'
    | 'post_hoc_validate'
    | 'segment_definition_array';

// ─── Errors ───────────────────────────────────────────────────────────

/**
 * A gate refused the prompt/destination pairing.
 *
 * One error class with an `errorCode` rather than four classes: the four gates
 * differ in what they check, not in how a caller recovers (fix the prompt or
 * pick another destination), and a single class keeps the invoke handler's catch
 * block from growing a branch per gate. `details` carries the gate-specific
 * payload so a UI can render the actual unmet requirement.
 */
export class GateError extends Error {
    readonly statusCode: number;
    readonly code: string;
    readonly details: Record<string, unknown>;

    constructor(
        code: string,
        message: string,
        details: Record<string, unknown> = {},
        statusCode = 422,
    ) {
        super(message);
        this.name = 'GateError';
        this.code = code;
        this.details = details;
        this.statusCode = statusCode;
    }
}

// ─── Profiles ─────────────────────────────────────────────────────────

/** What a destination can be asked to do. */
export interface DestinationProfile {
    providerId: ProviderType;
    providerModelId: string;
    /** Distinct system/user/assistant turns, versus one flat prompt string. */
    supportsRoles: boolean;
    /** Tool/function declarations with JSON Schema arguments. */
    supportsToolUse: boolean;
    /** Non-text input parts (image/video/audio/file) in the request. */
    supportsMultimodal: boolean;
    supportsStreaming: boolean;
    /** A native "respond as this schema" facility (structured output or tools). */
    supportsNativeStructuredOutput: boolean;
    /** Per-request time ranges scoping the analysis to spans of an asset. */
    supportsTimeBasedSegmentation: boolean;
    /** Named media sources referenced inline from the prompt body. */
    supportsEntityAnchor: boolean;
    /** Explicit cache boundaries inside the request (Bedrock `cachePoint`). */
    supportsPromptCaching: boolean;
    /** The enforcement modes this destination can actually honour. */
    supportedEnforcementModes: readonly EnforcementMode[];
    /** True when the provider needs tenant-supplied credentials to be callable. */
    requiresCredentials: boolean;
}

/**
 * Per-provider protocol facts.
 *
 * These describe the API SHAPE, so they are static. TwelveLabs is the instructive
 * case: it is the only destination with named media sources and per-request time
 * ranges, and the only one with NO role concept — which is exactly why the v2
 * spec stopped treating "a prompt" as a string.
 */
const PROVIDER_PROTOCOLS: Record<
    ProviderType,
    Omit<DestinationProfile, 'providerId' | 'providerModelId' | 'supportsMultimodal' | 'supportsStreaming'>
> = {
    bedrock: {
        supportsRoles: true,
        supportsToolUse: true,
        supportsNativeStructuredOutput: true,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: true,
        supportedEnforcementModes: [
            'native_structured_output',
            'native_tool_schema',
            'prompt_instructed',
            'post_hoc_validate',
        ],
        requiresCredentials: false, // IAM
    },
    fireworks: {
        supportsRoles: true,
        supportsToolUse: true,
        supportsNativeStructuredOutput: true,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: [
            'native_structured_output',
            'native_tool_schema',
            'prompt_instructed',
            'post_hoc_validate',
        ],
        requiresCredentials: true,
    },
    // Meta Muse Spark over the OpenAI-compatible Chat Completions surface. Every
    // flag here is a documented capability, not an assumption:
    //   roles      — user / assistant / developer / system / tool, with `developer`
    //                outranking `user` (`system` is accepted for compatibility and
    //                merged at the same level).
    //   tools      — parallel tool calls with streamed tool-call arguments.
    //   structured — "Structured output: return valid JSON that matches your schema".
    //   caching    — prompt caching is a first-class feature, billed at a distinct
    //                cached-input rate and reported as `cached_tokens`; declaring it
    //                false would forgo a real discount on the busiest path.
    // Time-based segmentation and entity anchors stay false: those are the Pegasus
    // video protocol, which Muse Spark does not implement.
    meta: {
        supportsRoles: true,
        supportsToolUse: true,
        supportsNativeStructuredOutput: true,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: true,
        supportedEnforcementModes: [
            'native_structured_output',
            'native_tool_schema',
            'prompt_instructed',
            'post_hoc_validate',
        ],
        requiresCredentials: true,
    },
    // fal endpoints take a per-endpoint JSON body at `https://fal.run/{id}`.
    // There is no messages array, so there is nothing for a role to attach to and
    // no tool-calling protocol at all.
    fal: {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: ['prompt_instructed', 'post_hoc_validate'],
        requiresCredentials: true,
    },
    // TwelveLabs Pegasus: one `prompt` string (or an array of segment
    // definitions), named `media_sources`, and optional per-definition time
    // ranges. No roles, no tools.
    twelvelabs: {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: true, // via segment_definition_array
        supportsTimeBasedSegmentation: true,
        supportsEntityAnchor: true,
        supportsPromptCaching: false,
        supportedEnforcementModes: ['segment_definition_array', 'prompt_instructed', 'post_hoc_validate'],
        requiresCredentials: true,
    },
    // Hugging Face Inference Providers, called through router.huggingface.co with one
    // pinned downstream per catalog row. The first
    // release covers image, video, speech-to-text and text-to-speech only; chat is out of
    // scope, so like fal there is no messages array, no roles and no tool calling, and
    // structure comes only from the prompt. It authenticates with an HF inference token.
    huggingface: {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: ['prompt_instructed', 'post_hoc_validate'],
        requiresCredentials: true,
    },
    // Higgsfield takes a per-endpoint JSON body at
    // `https://api.higgsfield.ai/{endpoint}` and returns a request id to poll —
    // an asynchronous image/video generation API. Like fal, there is no messages
    // array, so nothing for a role to attach to and no tool-calling protocol;
    // structure comes only from the prompt. It authenticates with an API
    // key/secret, so it requires credentials.
    higgsfield: {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: ['prompt_instructed', 'post_hoc_validate'],
        requiresCredentials: true,
    },
    // Amazon Transcribe takes no prompt at all: an S3 media URI in, a transcript
    // document out. Every prompt-shaped capability is therefore false, and the
    // enforcement list is empty rather than `prompt_instructed` — there is no
    // prompt to instruct, so claiming that mode would let a gate pass a contract
    // this destination cannot honour.
    'aws-transcribe': {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: [],
        requiresCredentials: false, // IAM
    },
    // ElevenLabs takes a per-endpoint JSON body at `api.elevenlabs.io`: a `text`
    // string for text-to-speech and sound effects, a `prompt` for music, and audio
    // bytes for Scribe. There is no messages array, so there is nothing for a role
    // to attach to and no tool protocol. The enforcement list is EMPTY, as for
    // `aws-transcribe`: no ElevenLabs endpoint returns a text document an output
    // contract could be checked against (they return audio, or a transcript of the
    // audio), and for text-to-speech the prompt is SPOKEN, not obeyed — so
    // `prompt_instructed` would let a gate pass a contract this destination cannot
    // honour, and the instruction would be read aloud.
    elevenlabs: {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: [],
        requiresCredentials: true,
    },
    // AudioShake takes a media URL and a list of model targets at
    // `api.audioshake.ai/tasks` and returns separated stems, lyric transcripts and
    // analysis JSON. There is no prompt anywhere in that request — no messages, no
    // roles, no tool protocol — so, as for `aws-transcribe`, the enforcement list is
    // EMPTY: claiming `prompt_instructed` would let a gate pass a contract this
    // destination has no prompt to honour.
    audioshake: {
        supportsRoles: false,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: [],
        requiresCredentials: true,
    },
    custom: {
        supportsRoles: true,
        supportsToolUse: true,
        supportsNativeStructuredOutput: true,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: [
            'native_structured_output',
            'native_tool_schema',
            'prompt_instructed',
            'post_hoc_validate',
        ],
        requiresCredentials: true,
    },
    // Self-hosted runtime models (vLLM on SageMaker). The async text worker can
    // only instruct a schema in the prompt and validate the answer
    // (`workers/async-job-worker/runtime-text.ts`), so native enforcement is not
    // claimed here: a `strict` prompt is refused rather than silently weakened.
    internal: {
        supportsRoles: true,
        supportsToolUse: false,
        supportsNativeStructuredOutput: false,
        supportsTimeBasedSegmentation: false,
        supportsEntityAnchor: false,
        supportsPromptCaching: false,
        supportedEnforcementModes: ['prompt_instructed', 'post_hoc_validate'],
        requiresCredentials: false,
    },
};

/**
 * TwelveLabs Pegasus hosted on Amazon Bedrock.
 *
 * The `twelvelabs` protocol in every respect but credentials: the Bedrock body
 * carries the same prompt / segment-definition / named-media-source shapes
 * (verified live, including reference images in `media_sources`), and IAM
 * authenticates the call, so no tenant key is required.
 */
const BEDROCK_PEGASUS_PROTOCOL: (typeof PROVIDER_PROTOCOLS)[ProviderType] = {
    ...PROVIDER_PROTOCOLS.twelvelabs,
    requiresCredentials: false, // IAM
};

/** Modality tokens that are NOT text — the presence of any means multimodal. */
const NON_TEXT_MODALITIES = ['image', 'video', 'audio', 'speech', 'document', 'file'];

/**
 * Build the profile for a resolved destination.
 *
 * `supportsMultimodal` comes from the catalog rather than the provider table
 * because it is a per-MODEL fact: Bedrock hosts both Claude (multimodal) and
 * Titan Embeddings (text only), and a static "bedrock is multimodal" claim would
 * route a video prompt at a text-only model.
 */
export function buildDestinationProfile(model: ResolvedModel): DestinationProfile {
    // Pegasus speaks the same protocol on Bedrock as on TwelveLabs — one prompt
    // string or an array of segment definitions, named media sources, no roles, no
    // tools — so a Bedrock-hosted Pegasus takes Pegasus's profile, not Bedrock's
    // chat profile (which would refuse every segment prompt as unsupported). Only
    // the credential requirement differs: Bedrock authenticates with IAM.
    const protocol = isBedrockPegasus(model)
        ? BEDROCK_PEGASUS_PROTOCOL
        : (PROVIDER_PROTOCOLS[model.providerId] ?? PROVIDER_PROTOCOLS.custom);
    const inputs = (model.inputModalities ?? []).map((m) => m.toLowerCase());
    return {
        ...protocol,
        providerId: model.providerId,
        providerModelId: model.providerModelId,
        // An under-described catalog entry (no synced modalities) is treated as
        // multimodal-capable rather than blocked: the destination's own API will
        // reject an image it cannot read, and failing closed here would make
        // every freshly-synced model unusable for vision prompts.
        supportsMultimodal:
            inputs.length === 0 || inputs.some((m) => NON_TEXT_MODALITIES.includes(m)),
        supportsStreaming: model.supportsStreaming,
    };
}

// ─── Gate 1: needs ────────────────────────────────────────────────────

/** One need the destination cannot satisfy. */
export interface UnmetNeed {
    need: keyof PromptNeeds | 'produces';
    reason: string;
}

/**
 * Compare what the prompt needs against the destination's PROTOCOL.
 *
 * Protocol facts only — roles, segmentation, inline references — because per-model
 * limits (media counts, structured output, caching) are the fit check's job
 * ({@link checkFit}). The two run together in {@link applyGates}.
 */
export function findUnmetNeeds(needs: PromptNeeds, profile: DestinationProfile): UnmetNeed[] {
    const unmet: UnmetNeed[] = [];
    if (needs.roles && !profile.supportsRoles) {
        unmet.push({
            need: 'roles',
            reason: `${profile.providerId} has no role concept; the prompt's system/user separation would be flattened into one blob`,
        });
    }
    if (needs.inputModalities.some((m) => m !== 'text') && !profile.supportsMultimodal) {
        unmet.push({ need: 'inputModalities', reason: `${profile.providerModelId} accepts text input only` });
    }
    if (needs.segmentation && !profile.supportsTimeBasedSegmentation && !profile.supportsRoles) {
        // A segmentation prompt under `video_model` needs Pegasus; under
        // `transcript_cues` any text model (one with roles) answers it.
        unmet.push({
            need: 'segmentation',
            reason: `${profile.providerId} cannot produce time-based segments and has no text protocol for the transcript method`,
        });
    }
    return unmet;
}

/**
 * Gate 1 — needs.
 *
 * @throws {GateError} PROMPT_CAPABILITY_UNSUPPORTED when a need is unmet
 */
export function checkNeedsGate(needs: PromptNeeds, profile: DestinationProfile): void {
    const unmet = findUnmetNeeds(needs, profile);
    if (unmet.length > 0) {
        const summary = unmet.map((u) => u.reason).join('; ');
        throw new GateError(
            'PROMPT_CAPABILITY_UNSUPPORTED',
            `Destination '${profile.providerId}/${profile.providerModelId}' cannot satisfy this prompt: ${summary}`,
            { unmet },
        );
    }
}

// ─── Gate 2: integration ──────────────────────────────────────────────

/**
 * Gate 2 — integration.
 *
 * A destination that needs tenant-supplied credentials and has none is not a
 * destination. Checked before translation so the caller gets
 * "configure the fal integration" rather than a 401 from a third party.
 *
 * @throws {GateError} PROMPT_INTEGRATION_MISSING
 */
export function checkIntegrationGate(
    profile: DestinationProfile,
    credentials: { apiKey?: string; endpoint?: string } | undefined,
): void {
    if (!profile.requiresCredentials) return;
    if (credentials?.apiKey || credentials?.endpoint) return;
    throw new GateError(
        'PROMPT_INTEGRATION_MISSING',
        `Provider '${profile.providerId}' requires credentials from the Integration Service before it can be invoked`,
        { missing: [profile.providerId] },
    );
}

// ─── Gate 3: cost ─────────────────────────────────────────────────────

/**
 * Default pass ceiling, matching the Prompt Service's `DEFAULT_MAX_PASS_COUNT`.
 * The Prompt Service checks it at publish so an author sees the problem in
 * the editor, and this service re-checks it at invoke because the destination — and
 * therefore the real cost of a pass — is only known here.
 */
export const DEFAULT_MAX_PASS_COUNT = 10;

/** Pass ceiling from the environment, with the shared default. */
export function maxPassCount(): number {
    const raw = process.env.MAX_PROMPT_PASS_COUNT;
    const parsed = raw ? Number.parseInt(raw, 10) : NaN;
    return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_MAX_PASS_COUNT;
}

/**
 * Gate 3 — cost. Each segmentation definition is a full pass over the media.
 *
 * @throws {GateError} PROMPT_COST_GATE
 */
export function checkCostGate(passCount: number, threshold = maxPassCount()): void {
    if (passCount > threshold) {
        throw new GateError(
            'PROMPT_COST_GATE',
            `This prompt requests ${passCount} independent passes over the media, above the ceiling of ${threshold}. ` +
                'Consolidate definitions with identical field shapes, or raise the limit deliberately.',
            { passCount, threshold },
        );
    }
}

// ─── Enforcement-mode resolution ──────────────────────────────────────

/** The enforcement mode actually applied, and why it may differ from the ideal. */
export interface ResolvedEnforcement {
    mode: EnforcementMode;
    /** True when the model has no native structured output and best effort was taken. */
    degraded: boolean;
    requestedMode: EnforcementMode;
    /** Validate the answer and retry once on a violation. */
    retryOnViolation: boolean;
}

/**
 * Decide how to enforce the output schema on this destination (design §9
 * item 5). The author chose only `strict` or best effort:
 *
 *   - **strict** → the model must enforce natively; otherwise the fit check already
 *     refused it (`cannot_run`), and this function refuses too.
 *   - **best effort** → native when the model has it; otherwise the schema is
 *     instructed in the prompt and the answer validated, with one retry.
 *
 * `segment_definition_array` is chosen for a segmentation prompt on a Pegasus
 * destination, where the definitions are the request.
 *
 * @throws {GateError} PROMPT_ENFORCEMENT_UNSUPPORTED under `strict`
 */
export function resolveEnforcement(
    args: { strict: boolean; nativeStructuredOutput: boolean; segmentation: boolean },
    profile: DestinationProfile,
): ResolvedEnforcement {
    if (args.segmentation && profile.supportedEnforcementModes.includes('segment_definition_array')) {
        return {
            mode: 'segment_definition_array',
            degraded: false,
            requestedMode: 'segment_definition_array',
            retryOnViolation: false,
        };
    }
    const nativeMode: EnforcementMode | null = profile.supportedEnforcementModes.includes(
        'native_structured_output',
    )
        ? 'native_structured_output'
        : profile.supportedEnforcementModes.includes('native_tool_schema')
          ? 'native_tool_schema'
          : null;
    if (args.nativeStructuredOutput && nativeMode) {
        return { mode: nativeMode, degraded: false, requestedMode: nativeMode, retryOnViolation: false };
    }
    if (args.strict) {
        throw new GateError(
            'PROMPT_ENFORCEMENT_UNSUPPORTED',
            `Destination '${profile.providerId}/${profile.providerModelId}' has no native structured output ` +
                "and the prompt's output is strict",
            { supportedModes: profile.supportedEnforcementModes },
        );
    }
    return {
        mode: 'post_hoc_validate',
        degraded: true,
        requestedMode: nativeMode ?? 'native_structured_output',
        retryOnViolation: true,
    };
}

// ─── Composite ────────────────────────────────────────────────────────

export interface GateOutcome {
    profile: DestinationProfile;
    enforcement: ResolvedEnforcement | null;
    /** The fit verdict, with adaptations and the merged settings. */
    fit: FitResult;
}

/**
 * Run the gates and the fit check in order: needs (is this pairing possible at
 * all?), integration (can we reach it?), cost (should we?), then the per-model fit
 * check, then enforcement. Each answers a strictly cheaper question than the last
 * is worth asking.
 *
 * @throws {GateError}
 */
export function applyGates(
    compiled: CompileResult,
    model: ResolvedModel,
    credentials: { apiKey?: string; endpoint?: string } | undefined,
    fitOptions: Partial<FitOptions> = {},
): GateOutcome {
    const profile = buildDestinationProfile(model);

    checkNeedsGate(compiled.needs, profile);
    checkIntegrationGate(profile, credentials);
    checkCostGate(compiled.needs.passCount);

    const fit = checkFit(compiled, model, { maxPassCount: maxPassCount(), ...fitOptions });
    if (fit.verdict === 'cannot_run') {
        throw new GateError('PROMPT_CAPABILITY_UNSUPPORTED', `This prompt cannot run on ${profile.providerId}/${profile.providerModelId}: ${fit.reason}`, {
            reason: fit.reason,
        });
    }

    const wantsSchema = compiled.needs.jsonOutput || compiled.needs.segmentation;
    const enforcement = wantsSchema
        ? resolveEnforcement(
              {
                  strict: compiled.output?.strict ?? false,
                  // Native when the catalog says so; a model with no declaration on a
                  // provider whose protocol has native output is trusted (profile).
                  nativeStructuredOutput:
                      fit.nativeStructuredOutput ||
                      (model.metadata?.capabilities?.structuredOutput === undefined &&
                          profile.supportsNativeStructuredOutput),
                  segmentation: compiled.needs.segmentation,
              },
              profile,
          )
        : null;

    return { profile, enforcement, fit };
}
