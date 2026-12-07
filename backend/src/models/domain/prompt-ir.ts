/**
 * TypeScript mirror of the Prompt Service v2 `/compile` contract.
 *
 * This is the ENTIRE interface between the two services. The Prompt Service owns
 * template storage, validation, and rendering into this provider-agnostic
 * intermediate representation; the Models Service owns destination selection,
 * IR→wire translation, transport, and response normalization.
 *
 * Two rules keep that boundary honest, and both are checkable by reading this
 * file:
 *
 *   1. No provider field name appears here. There is no `source.bytes`, no
 *      `inlineData`, no `image_url`, no `media_sources`. If one ever does, the
 *      Prompt Service has started making destination decisions.
 *   2. The Models Service reads NOTHING else about a prompt. It never fetches a
 *      draft, a segment list, or a slot definition — everything it needs to
 *      select and gate a destination is in `CompileResult`.
 *
 * Field names are camelCase because that is what arrives on the wire: the Prompt
 * Service serializes through `shared_utilities.json_response`, which dumps
 * Pydantic `BaseResponse` models with `by_alias=True` and a `to_camel` alias
 * generator. Opaque author-authored maps (`jsonSchema`, `inputSchema`,
 * `fields`) keep their inner keys verbatim — those keys are user data, not
 * field names.
 *
 * Pure TypeScript — NO AWS SDK imports.
 *
 */

// ─── Enum unions (mirrors of the Prompt Service's StrEnums) ───────────

/** Segment role. `none` means the destination has no role concept at all. */
export type IrRole = 'system' | 'user' | 'assistant' | 'tool' | 'none';

/** IR part type — the content kinds a rendered prompt can carry. */
export type IrPartType =
    | 'text'
    | 'image_ref'
    | 'video_ref'
    | 'audio_ref'
    | 'file_ref'
    | 'json_schema'
    | 'schema_ref'
    | 'entity_ref';

/** How the destination is asked to conform to the output schema. */
export type EnforcementMode =
    | 'native_structured_output'
    | 'native_tool_schema'
    | 'prompt_instructed'
    | 'post_hoc_validate'
    | 'segment_definition_array';

/** What to do when the chosen destination cannot honour `enforcementMode`. */
export type OnUnsupported =
    | 'reject_destination'
    | 'degrade_to_prompt_instruction'
    | 'validate_and_retry';

/** The shape of call the prompt was authored for. */
export type InvocationMode = 'single_shot' | 'agent_step' | 'workflow_node' | 'chat_turn';

/** How prior conversation turns were folded into the render. */
export type HistoryPolicyKind = 'none' | 'full' | 'windowed' | 'summarized';

/** Declared input modality of a media part or entity anchor. */
export type PromptInputModality = 'text' | 'image' | 'video' | 'audio' | 'file';

/** Declared output modality of the prompt. */
export type PromptOutputModality = 'text' | 'image' | 'video' | 'audio' | 'json' | 'timecoded_segments';

/** Prompt category. */
export type PromptCategory =
    | 'chat'
    | 'completion'
    | 'vision'
    | 'image_gen'
    | 'video_gen'
    | 'audio'
    | 'embedding'
    | 'tool'
    | 'video_analysis';

// ─── IR ───────────────────────────────────────────────────────────────

/**
 * One provider-agnostic content part.
 *
 * `cacheable` is an author intent, not a provider directive: it says "a cache
 * boundary belongs after this part". Destinations that support prompt caching
 * (Bedrock's `cachePoint`) honour it; the rest ignore it silently, which is why
 * it is a boolean here rather than a provider-shaped object.
 */
export interface IrPart {
    type: IrPartType;
    text?: string | null;
    mediaUrl?: string | null;
    mediaType?: PromptInputModality | string | null;
    entityName?: string | null;
    /** Opaque author-authored JSON Schema — inner keys verbatim. */
    jsonSchema?: Record<string, unknown> | null;
    cacheable?: boolean;
}

/** One role-tagged group of parts. */
export interface IrMessage {
    role: IrRole;
    parts: IrPart[];
}

/** A named visual-entity anchor. */
export interface EntityAnchor {
    name: string;
    mediaType: PromptInputModality | string;
    mediaUrl: string;
    description?: string;
}

/** The rendered, provider-agnostic prompt. */
export interface IntermediateRepresentation {
    messages: IrMessage[];
    entityAnchors: EntityAnchor[];
    estimatedTokens: number;
}

// ─── Gating inputs ────────────────────────────────────────────────────

/**
 * What the prompt REQUIRES of a destination.
 *
 * Derived by the Prompt Service from the content at publish time, never asserted
 * by an author, so a prompt cannot claim it does not need what it plainly uses.
 * The capability gate compares these against the destination profile.
 */
export interface CapabilityRequirements {
    needsRoles: boolean;
    needsToolUse: boolean;
    needsMultimodal: boolean;
    needsStreaming: boolean;
    needsJsonOutput: boolean;
    needsTimeBasedSegmentation: boolean;
    needsEntityAnchor: boolean;
}

/** Declared input/output modalities. */
export interface ModalityIo {
    input: (PromptInputModality | string)[];
    output: (PromptOutputModality | string)[];
}

/** A tool the prompt expects the destination to expose. */
export interface PromptToolDefinition {
    name: string;
    description: string;
    /** Opaque JSON Schema — property names are the tool author's. */
    inputSchema: Record<string, unknown>;
}

/** A pinned managed-schema reference. */
export interface SchemaRef {
    schemaId: string;
    typedSchema: string;
    major: number;
}

/**
 * One decomposed slice of an output schema, billed as an independent full pass
 * over the media. This is the TwelveLabs Pegasus shape.
 */
export interface SegmentDefinition {
    name: string;
    prompt: string;
    /** Opaque flattened field shape — property names are the author's. */
    fields: Record<string, unknown>;
    timeRanges: Record<string, unknown>[];
    maxTokens?: number | null;
}

/**
 * The prompt's output-conformance contract.
 *
 * Distinct from an `schema_ref` PART, which merely renders a schema into the
 * prompt as text. This is the pinned dependency edge plus instructions on how to
 * ask the destination to honour it.
 */
export interface OutputContract {
    schemaRef?: SchemaRef | null;
    jsonSchema?: Record<string, unknown> | null;
    enforcementMode: EnforcementMode;
    onUnsupported: OnUnsupported;
    /**
     * How many independent full passes over the media this contract costs. The
     * cost gate reads this and nothing else: Pegasus bills each segment
     * definition as its own full video pass, so a 12-definition contract on a
     * 90-minute asset is twelve passes, not one.
     */
    passCount: number;
    segmentDefinitions: SegmentDefinition[];
}

/** How prior turns were folded in. */
export interface HistoryPolicy {
    kind: HistoryPolicyKind;
    window?: number | null;
}

/** A tool binding declared on the prompt. */
export interface ToolBinding {
    name: string;
    description: string;
    inputSchema?: Record<string, unknown> | null;
    schemaRef?: SchemaRef | null;
}

/** How the prompt expects to be invoked. */
export interface InvocationContext {
    invocationMode: InvocationMode;
    historyPolicy: HistoryPolicy;
    toolBindings: ToolBinding[];
    guardrailRef?: string | null;
}

/**
 * One binding the caller must supply before this prompt can be invoked.
 *
 * A non-empty `awaitingBindings` with `required: true` is a hard stop — the
 * binding gate. Surfacing them as data rather than as an error
 * message lets a UI render "connect a guardrail" affordances instead of a wall
 * of text.
 */
export interface AwaitingBinding {
    bindingType: string;
    placeholder: string;
    substituteInto?: string | null;
    required: boolean;
    description: string;
}

// ─── The compile result ───────────────────────────────────────────────

/**
 * What `POST /prompts/{id}/compile` returns.
 *
 * Everything the Models Service needs to select a destination, gate it, and
 * translate — with no second call to the Prompt Service and no knowledge of
 * prompt internals.
 */
export interface CompileResult {
    promptId: string;
    version: number;
    alias?: string | null;
    /**
     * The prompt's display name and slug AT COMPILE TIME, carried so the invocation
     * can snapshot them (`ResourceSnapshot.nameAtWrite` / `coordinate`) and a value's
     * provenance can be labelled without a catalog lookup.
     */
    name: string;
    slug: string;
    category: PromptCategory | string;
    modalityIo: ModalityIo;
    capabilityRequirements: CapabilityRequirements;
    ir: IntermediateRepresentation;
    toolDefinitions: PromptToolDefinition[];
    outputContract?: OutputContract | null;
    /** Compiled Draft 2020-12 schema the response must conform to — verbatim. */
    resolvedOutputSchema?: Record<string, unknown> | null;
    awaitingBindings: AwaitingBinding[];
    invocationContext: InvocationContext;
    /** Names of slots whose values were redacted under a `redact` PII policy. */
    redactedSlots: string[];
}

// ─── Defaults ─────────────────────────────────────────────────────────

/**
 * Fill the gaps a `{ data, meta }` response leaves.
 *
 * The Prompt Service serializes with `exclude_none=True`, so optional fields
 * arrive absent rather than null, and a caller that reads
 * `result.capabilityRequirements.needsRoles` on a minimal prompt would read
 * through `undefined`. Normalizing once here means every consumer downstream —
 * gates, translator, adapters — can treat the shape as total.
 */
export function normalizeCompileResult(raw: Partial<CompileResult>): CompileResult {
    const ir = raw.ir ?? {};
    return {
        promptId: raw.promptId ?? '',
        version: raw.version ?? 0,
        alias: raw.alias ?? null,
        name: raw.name ?? '',
        slug: raw.slug ?? '',
        category: raw.category ?? 'chat',
        modalityIo: {
            input: raw.modalityIo?.input ?? [],
            output: raw.modalityIo?.output ?? [],
        },
        capabilityRequirements: {
            needsRoles: raw.capabilityRequirements?.needsRoles ?? false,
            needsToolUse: raw.capabilityRequirements?.needsToolUse ?? false,
            needsMultimodal: raw.capabilityRequirements?.needsMultimodal ?? false,
            needsStreaming: raw.capabilityRequirements?.needsStreaming ?? false,
            needsJsonOutput: raw.capabilityRequirements?.needsJsonOutput ?? false,
            needsTimeBasedSegmentation:
                raw.capabilityRequirements?.needsTimeBasedSegmentation ?? false,
            needsEntityAnchor: raw.capabilityRequirements?.needsEntityAnchor ?? false,
        },
        ir: {
            messages: (ir as IntermediateRepresentation).messages ?? [],
            entityAnchors: (ir as IntermediateRepresentation).entityAnchors ?? [],
            estimatedTokens: (ir as IntermediateRepresentation).estimatedTokens ?? 0,
        },
        toolDefinitions: raw.toolDefinitions ?? [],
        outputContract: raw.outputContract
            ? {
                  schemaRef: raw.outputContract.schemaRef ?? null,
                  jsonSchema: raw.outputContract.jsonSchema ?? null,
                  enforcementMode: raw.outputContract.enforcementMode ?? 'native_structured_output',
                  onUnsupported: raw.outputContract.onUnsupported ?? 'reject_destination',
                  passCount: raw.outputContract.passCount ?? 1,
                  segmentDefinitions: (raw.outputContract.segmentDefinitions ?? []).map((d) => ({
                      name: d.name,
                      prompt: d.prompt ?? '',
                      fields: d.fields ?? {},
                      timeRanges: d.timeRanges ?? [],
                      maxTokens: d.maxTokens ?? null,
                  })),
              }
            : null,
        resolvedOutputSchema: raw.resolvedOutputSchema ?? null,
        awaitingBindings: raw.awaitingBindings ?? [],
        invocationContext: {
            invocationMode: raw.invocationContext?.invocationMode ?? 'single_shot',
            historyPolicy: {
                kind: raw.invocationContext?.historyPolicy?.kind ?? 'none',
                window: raw.invocationContext?.historyPolicy?.window ?? null,
            },
            toolBindings: raw.invocationContext?.toolBindings ?? [],
            guardrailRef: raw.invocationContext?.guardrailRef ?? null,
        },
        redactedSlots: raw.redactedSlots ?? [],
    };
}
