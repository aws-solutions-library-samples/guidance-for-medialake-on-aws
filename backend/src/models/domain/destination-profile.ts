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
import type {
    AwaitingBinding,
    CapabilityRequirements,
    CompileResult,
    EnforcementMode,
    OutputContract,
} from './prompt-ir.js';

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
    internal: {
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

// ─── Gate 1: capability ───────────────────────────────────────────────

/** One requirement the destination cannot satisfy. */
export interface UnmetCapability {
    requirement: keyof CapabilityRequirements;
    reason: string;
}

/**
 * Compare the prompt's requirements against the destination profile.
 *
 * `needsStreaming` is deliberately NOT a hard failure here: a prompt that
 * *prefers* streaming still produces a correct non-streamed answer, so blocking
 * it would refuse a working pairing over a latency preference. It is returned as
 * a warning by {@link checkCapabilityGate} instead.
 */
export function findUnmetCapabilities(
    requirements: CapabilityRequirements,
    profile: DestinationProfile,
): UnmetCapability[] {
    const unmet: UnmetCapability[] = [];

    if (requirements.needsRoles && !profile.supportsRoles) {
        unmet.push({
            requirement: 'needsRoles',
            reason: `${profile.providerId} has no role concept; the prompt's system/user separation would be flattened into one blob`,
        });
    }
    if (requirements.needsToolUse && !profile.supportsToolUse) {
        unmet.push({
            requirement: 'needsToolUse',
            reason: `${profile.providerId} exposes no tool-calling protocol`,
        });
    }
    if (requirements.needsMultimodal && !profile.supportsMultimodal) {
        unmet.push({
            requirement: 'needsMultimodal',
            reason: `${profile.providerModelId} accepts text input only`,
        });
    }
    if (requirements.needsTimeBasedSegmentation && !profile.supportsTimeBasedSegmentation) {
        unmet.push({
            requirement: 'needsTimeBasedSegmentation',
            reason: `${profile.providerId} cannot scope analysis to time ranges of an asset`,
        });
    }
    if (requirements.needsEntityAnchor && !profile.supportsEntityAnchor) {
        unmet.push({
            requirement: 'needsEntityAnchor',
            reason: `${profile.providerId} has no named media sources, so an entity anchor cannot be referenced from the prompt body`,
        });
    }
    return unmet;
}

/** Non-blocking capability mismatches. */
export interface CapabilityWarning {
    requirement: keyof CapabilityRequirements;
    reason: string;
}

export interface CapabilityGateResult {
    warnings: CapabilityWarning[];
}

/**
 * Gate 1 — capability.
 *
 * @throws {GateError} PROMPT_CAPABILITY_UNSUPPORTED when a hard requirement is unmet
 */
export function checkCapabilityGate(
    requirements: CapabilityRequirements,
    profile: DestinationProfile,
): CapabilityGateResult {
    const unmet = findUnmetCapabilities(requirements, profile);
    if (unmet.length > 0) {
        const summary = unmet.map((u) => u.reason).join('; ');
        throw new GateError(
            'PROMPT_CAPABILITY_UNSUPPORTED',
            `Destination '${profile.providerId}/${profile.providerModelId}' cannot satisfy this prompt: ${summary}`,
            { unmet },
        );
    }

    const warnings: CapabilityWarning[] = [];
    if (requirements.needsStreaming && !profile.supportsStreaming) {
        warnings.push({
            requirement: 'needsStreaming',
            reason: `${profile.providerModelId} does not stream; the response will be returned whole`,
        });
    }
    return { warnings };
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

// ─── Gate 3: binding ──────────────────────────────────────────────────

/**
 * Gate 3 — binding.
 *
 * `awaitingBindings` is the Prompt Service telling the caller "this prompt is
 * structurally complete but something must be connected first" — a guardrail, a
 * tool, a media source. Only `required` entries block; the optional ones are
 * informational and are handed back so a UI can offer them.
 *
 * @throws {GateError} PROMPT_BINDING_REQUIRED
 */
export function checkBindingGate(awaiting: AwaitingBinding[]): AwaitingBinding[] {
    const required = awaiting.filter((b) => b.required);
    if (required.length > 0) {
        const names = required.map((b) => `${b.bindingType}:${b.placeholder}`).join(', ');
        throw new GateError(
            'PROMPT_BINDING_REQUIRED',
            `This prompt has unresolved required bindings and cannot be invoked: ${names}`,
            { awaitingBindings: required },
            400,
        );
    }
    return awaiting;
}

// ─── Gate 4: cost ─────────────────────────────────────────────────────

/**
 * Default per-tenant pass-count ceiling, matching the Prompt Service's
 * `DEFAULT_MAX_PASS_COUNT`. Kept in sync deliberately: the Prompt Service checks
 * it at publish so an author sees the problem in the editor, and this service
 * re-checks it at invoke because the destination — and therefore the real cost of
 * a pass — is only known here.
 */
export const DEFAULT_MAX_PASS_COUNT = 6;

/** Tenant pass-count ceiling from the environment, with the shared default. */
export function maxPassCount(): number {
    const raw = process.env.MAX_PROMPT_PASS_COUNT;
    const parsed = raw ? Number.parseInt(raw, 10) : NaN;
    return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_MAX_PASS_COUNT;
}

/**
 * Gate 4 — cost.
 *
 * `passCount` is a cost MULTIPLIER, not a formatting detail: Pegasus bills each
 * segment definition as an independent full pass over the media, so a
 * 12-definition contract on a 90-minute asset is twelve full-length analyses.
 * Charging that silently is the failure mode this gate exists to prevent.
 *
 * @throws {GateError} PROMPT_COST_GATE
 */
export function checkCostGate(contract: OutputContract | null | undefined, threshold = maxPassCount()): void {
    const passCount = contract?.passCount ?? 1;
    if (passCount > threshold) {
        throw new GateError(
            'PROMPT_COST_GATE',
            `This prompt requests ${passCount} independent passes over the media, above the tenant limit of ${threshold}. ` +
                'Consolidate segment definitions with identical field shapes, or raise the limit deliberately.',
            { passCount, threshold },
        );
    }
}

// ─── Enforcement-mode resolution ──────────────────────────────────────

/** The enforcement mode actually applied, and why it may differ from the request. */
export interface ResolvedEnforcement {
    mode: EnforcementMode;
    /** True when `on_unsupported: degrade_to_prompt_instruction` was taken. */
    degraded: boolean;
    requestedMode: EnforcementMode;
    /** Set when `validate_and_retry` asked for post-hoc validation with retry. */
    retryOnViolation: boolean;
}

/**
 * Decide how to actually enforce the output contract on this destination.
 *
 * `on_unsupported` is the author's declared preference for exactly this
 * situation, so it is honoured rather than second-guessed:
 *
 *   - `reject_destination` — refuse. The author said conformance matters more
 *     than reaching this model.
 *   - `degrade_to_prompt_instruction` — ask in the prompt body instead. Weaker,
 *     but the author accepted that.
 *   - `validate_and_retry` — ask in the prompt body AND validate the response,
 *     retrying once on a violation.
 *
 * @throws {GateError} PROMPT_ENFORCEMENT_UNSUPPORTED under `reject_destination`
 */
export function resolveEnforcement(
    contract: OutputContract,
    profile: DestinationProfile,
): ResolvedEnforcement {
    const requested = contract.enforcementMode;

    if (profile.supportedEnforcementModes.includes(requested)) {
        return {
            mode: requested,
            degraded: false,
            requestedMode: requested,
            retryOnViolation: requested === 'post_hoc_validate',
        };
    }

    switch (contract.onUnsupported) {
        case 'degrade_to_prompt_instruction':
            return {
                mode: 'prompt_instructed',
                degraded: true,
                requestedMode: requested,
                retryOnViolation: false,
            };
        case 'validate_and_retry':
            return {
                mode: 'post_hoc_validate',
                degraded: true,
                requestedMode: requested,
                retryOnViolation: true,
            };
        case 'reject_destination':
        default:
            throw new GateError(
                'PROMPT_ENFORCEMENT_UNSUPPORTED',
                `Destination '${profile.providerId}/${profile.providerModelId}' cannot honour ` +
                    `enforcementMode '${requested}' (supports: ${profile.supportedEnforcementModes.join(', ')}), ` +
                    "and the prompt's onUnsupported policy is 'reject_destination'",
                {
                    requestedMode: requested,
                    supportedModes: profile.supportedEnforcementModes,
                },
            );
    }
}

// ─── Composite ────────────────────────────────────────────────────────

export interface GateOutcome {
    profile: DestinationProfile;
    enforcement: ResolvedEnforcement | null;
    warnings: CapabilityWarning[];
    /** Optional bindings passed through for the caller's information. */
    optionalBindings: AwaitingBinding[];
}

/**
 * Run all four gates in the order the spec defines, then resolve enforcement.
 *
 * Order matters and is not arbitrary: capability first (is this pairing possible
 * at all?), then integration (can we even reach it?), then binding (is the prompt
 * complete?), then cost (should we?). Each answers a strictly cheaper question
 * than the last is worth asking.
 *
 * @throws {GateError}
 */
export function applyGates(
    compiled: CompileResult,
    model: ResolvedModel,
    credentials: { apiKey?: string; endpoint?: string } | undefined,
): GateOutcome {
    const profile = buildDestinationProfile(model);

    const { warnings } = checkCapabilityGate(compiled.capabilityRequirements, profile);
    checkIntegrationGate(profile, credentials);
    const awaiting = checkBindingGate(compiled.awaitingBindings);
    checkCostGate(compiled.outputContract);

    const enforcement = compiled.outputContract
        ? resolveEnforcement(compiled.outputContract, profile)
        : null;

    return {
        profile,
        enforcement,
        warnings,
        optionalBindings: awaiting.filter((b) => !b.required),
    };
}
