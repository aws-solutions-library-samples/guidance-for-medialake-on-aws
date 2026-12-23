/**
 * TypeScript mirror of the Prompt Service v3 `/compile` contract.
 *
 * This is the ENTIRE interface between the two services. The Prompt Service owns
 * prompt storage, validation and rendering into this provider-agnostic
 * intermediate representation; the Models Service owns destination selection,
 * the fit check, IR→wire translation, transport and response normalization.
 *
 * Two rules keep that boundary honest, and both are checkable by reading this
 * file:
 *
 *   1. No provider field name appears here. A media part carries an ASSET
 *      REFERENCE (`ref.kind: 'asset'`) or a URL, never bytes, never a presigned
 *      grant; the Models Service resolves it with the representation the part's
 *      purpose asks for.
 *   2. The Models Service reads NOTHING else about a prompt. Everything it needs to
 *      fit and gate a destination is in `CompileResult`: `needs`, `produces`,
 *      `output.strict`, `settings`, the `segmentation` block.
 *
 * Field names are camelCase because that is what arrives on the wire: the Prompt
 * Service serializes through `shared_utilities.json_response`, which dumps
 * Pydantic `BaseResponse` models with `by_alias=True`. Author-authored maps
 * (`resolvedSchema`, a definition's `fields`) keep their inner keys verbatim —
 * those keys are user data, not field names.
 *
 * Pure TypeScript — NO AWS SDK imports.
 *
 */

// ─── Enum unions (mirrors of the Prompt Service's StrEnums) ───────────

export type IrRole = 'system' | 'user' | 'assistant' | 'tool';

export type PromptType = 'standard' | 'segmentation';

/** What a standard prompt produces. A segmentation prompt produces segments. */
export type Produces = 'text' | 'json' | 'image' | 'video' | 'audio';

/** Media kinds a part can carry. The three library kinds reference a collection entry. */
export type MediaPartType = 'image' | 'video' | 'audio' | 'file' | 'voice' | 'character' | 'style';

/** Why a media variable is given to the model — closed vocabulary. */
export type MediaPurpose =
    | 'context'
    | 'source'
    | 'reference'
    | 'subject'
    | 'style'
    | 'mask'
    | 'control'
    | 'first_frame'
    | 'last_frame'
    | 'voice'
    | 'driving_audio';

export type ControlType = 'depth' | 'edges' | 'pose' | 'segmentation' | 'other';

/** Which asset representation a part wants. */
export type Accepts = 'proxy' | 'original';

export type InputModality = 'text' | 'image' | 'video' | 'audio' | 'file';

export type TimeSource = 'video_model' | 'transcript_cues';

// ─── IR ───────────────────────────────────────────────────────────────

/**
 * A text run. `cacheBoundary` is an author intent, not a provider directive: it
 * says "a prompt-caching boundary belongs after this part". Destinations with an
 * explicit cache-point protocol (Bedrock `cachePoint`) honour it; the rest ignore
 * it silently.
 */
export interface IrTextPart {
    type: 'text';
    text: string;
    cacheBoundary?: boolean;
}

/** An asset reference or URL. Never presigned by the Prompt Service. */
export interface AssetRef {
    kind: 'asset' | 'url';
    assetId?: string | null;
    accepts?: Accepts | null;
    url?: string | null;
}

/** A reference-library entry (voice, character, style collection). */
export interface LibraryRef {
    collectionId: string;
    kind: 'voice' | 'character' | 'style';
}

/**
 * A media part: one item of a media variable, with the purpose the author gave it.
 * `name` is the variable (or `list.item` path) it came from, so the generation
 * translator can map it to the provider field for its purpose.
 */
export interface IrMediaPart {
    type: MediaPartType;
    name?: string;
    purpose?: MediaPurpose | null;
    controlType?: ControlType | null;
    strength?: number | null;
    ref?: AssetRef | null;
    library?: LibraryRef | null;
    /** A provider resource id supplied directly; restricts the run to that provider. */
    resourceId?: string | null;
}

export type IrPart = IrTextPart | IrMediaPart;

export interface IrMessage {
    role: IrRole;
    parts: IrPart[];
}

export interface IntermediateRepresentation {
    messages: IrMessage[];
}

export function isTextPart(part: IrPart): part is IrTextPart {
    return part.type === 'text';
}

export function isMediaPart(part: IrPart): part is IrMediaPart {
    return part.type !== 'text';
}

// ─── Segmentation ─────────────────────────────────────────────────────

export interface SchemaBinding {
    namespace: string;
    major?: number | null;
    blockId?: string | null;
}

/** A definition field as the API carries it: `{name, type, description, enum?, items?}`. */
export interface DefinitionField {
    name: string;
    type: string;
    description?: string;
    enum?: unknown[] | null;
    items?: Record<string, unknown> | null;
}

/**
 * One segmentation definition — a full pass over the media. `fields` arrives
 * as a list in author order; {@link definitionFieldsRecord} rebuilds the mapping the
 * Pegasus adapter sends.
 */
export interface SegmentationDefinition {
    id: string;
    description: string;
    coverage: 'sparse' | 'partition';
    timeRanges: Record<string, unknown>[];
    /** Image variable names, each an `image` variable with purpose `reference`. */
    referenceImages: string[];
    fields: DefinitionField[];
    schemaBinding?: SchemaBinding | null;
}

export interface SegmentDuration {
    min?: number | null;
    max?: number | null;
}

export interface SegmentationBlock {
    timeSource: TimeSource;
    segmentDuration?: SegmentDuration | null;
    definitions: SegmentationDefinition[];
}

/**
 * One segment definition in the shape the Pegasus adapters send: `name`, the
 * `prompt` (the author's description, with the generated coverage rule appended),
 * `fields` as a mapping in author order, per-definition `timeRanges`.
 */
export interface PegasusSegmentDefinition {
    name: string;
    prompt: string;
    fields: Record<string, unknown>;
    timeRanges: Record<string, unknown>[];
    maxTokens?: number | null;
    /** Reference image variable names this definition attaches (`<@name>`). */
    referenceImages?: string[];
}

/** The segmentation block's definitions in the Pegasus adapters' shape. */
export function toPegasusDefinitions(block: SegmentationBlock): PegasusSegmentDefinition[] {
    return block.definitions.map((d) => ({
        name: d.id,
        prompt: d.description,
        fields: definitionFieldsRecord(d),
        timeRanges: d.timeRanges,
        referenceImages: d.referenceImages,
    }));
}

/** `fields` in the `name → {type, description, enum?, items?}` form Pegasus takes. */
export function definitionFieldsRecord(definition: SegmentationDefinition): Record<string, unknown> {
    const out: Record<string, unknown> = {};
    for (const field of definition.fields) {
        const { name, ...spec } = field;
        out[name] = Object.fromEntries(Object.entries(spec).filter(([, v]) => v !== null && v !== undefined));
    }
    return out;
}

// ─── Output, settings, needs ──────────────────────────────────────────

export interface ResolvedOutput {
    /** Compiled Draft 2020-12 schema the response must conform to — verbatim. */
    resolvedSchema?: Record<string, unknown> | null;
    /** `strict`: refuse a model without native structured output. */
    strict: boolean;
}

export interface VoiceSettings {
    stability?: number | null;
    similarity?: number | null;
    style?: number | null;
    speed?: number | null;
}

/** Neutral model settings. A caller's values always override these. */
export interface PromptSettings {
    temperature?: number | null;
    maxTokens?: number | null;
    reasoningEffort?: string | null;
    negativePrompt?: string | null;
    aspectRatio?: string | null;
    resolution?: string | null;
    duration?: number | null;
    count?: number | null;
    seed?: number | null;
    guidance?: number | null;
    generateAudio?: boolean | null;
    enhancePrompt?: boolean | null;
    language?: string | null;
    outputFormat?: string | null;
    voiceSettings?: VoiceSettings | null;
}

export interface ModelRef {
    alias?: string | null;
    modelId?: string | null;
    providerId?: string | null;
}

/** What the prompt needs from a model, derived by the Prompt Service. */
export interface PromptNeeds {
    inputModalities: InputModality[];
    /** purpose → the most items of that purpose one run may supply. */
    mediaByPurpose: Record<string, number>;
    inlineReferences: boolean;
    jsonOutput: boolean;
    roles: boolean;
    segmentation: boolean;
    passCount: number;
    libraryKinds: string[];
}

export interface CompileWarning {
    code: string;
    message: string;
    field?: string | null;
}

// ─── The compile result ───────────────────────────────────────────────

/** What `POST /prompts/{ref}/compile` returns. */
export interface CompileResult {
    promptId: string;
    /** The semantic version compiled; `null` for a draft or inline compile. */
    version: string | null;
    draft: boolean;
    label?: string | null;
    range?: string | null;
    /** Display name and slug AT COMPILE TIME, for the invocation's resource snapshot. */
    name: string;
    slug: string;
    promptType: PromptType;
    produces: Produces;
    ir: IntermediateRepresentation;
    segmentation?: SegmentationBlock | null;
    output?: ResolvedOutput | null;
    settings: PromptSettings;
    recommendedModel?: ModelRef | null;
    needs: PromptNeeds;
    estimatedTokens: number;
    /** `sha256:` digest of the canonical content; `null`-safe for inline compiles. */
    contentDigest: string;
    warnings: CompileWarning[];
}

// ─── Defaults ─────────────────────────────────────────────────────────

/**
 * Fill the gaps a `{ data, meta }` response leaves.
 *
 * The Prompt Service serializes with `exclude_none=True`, so optional fields
 * arrive absent rather than null. Normalizing once here means every consumer
 * downstream — the fit check, translator, adapters — can treat the shape as total.
 */
export function normalizeCompileResult(raw: Partial<CompileResult>): CompileResult {
    const ir = raw.ir ?? { messages: [] };
    return {
        promptId: raw.promptId ?? '',
        version: raw.version ?? null,
        draft: raw.draft ?? false,
        label: raw.label ?? null,
        range: raw.range ?? null,
        name: raw.name ?? '',
        slug: raw.slug ?? '',
        promptType: raw.promptType ?? 'standard',
        produces: raw.produces ?? 'text',
        ir: {
            messages: (ir.messages ?? []).map((m) => ({
                role: m.role ?? 'user',
                parts: (m.parts ?? []).map(normalizePart),
            })),
        },
        segmentation: raw.segmentation
            ? {
                  timeSource: raw.segmentation.timeSource ?? 'video_model',
                  segmentDuration: raw.segmentation.segmentDuration ?? null,
                  definitions: (raw.segmentation.definitions ?? []).map((d) => ({
                      id: d.id,
                      description: d.description ?? '',
                      coverage: d.coverage ?? 'sparse',
                      timeRanges: d.timeRanges ?? [],
                      referenceImages: d.referenceImages ?? [],
                      fields: d.fields ?? [],
                      schemaBinding: d.schemaBinding ?? null,
                  })),
              }
            : null,
        output: raw.output
            ? { resolvedSchema: raw.output.resolvedSchema ?? null, strict: raw.output.strict ?? false }
            : null,
        settings: raw.settings ?? {},
        recommendedModel: raw.recommendedModel ?? null,
        needs: {
            inputModalities: raw.needs?.inputModalities ?? [],
            mediaByPurpose: raw.needs?.mediaByPurpose ?? {},
            inlineReferences: raw.needs?.inlineReferences ?? false,
            jsonOutput: raw.needs?.jsonOutput ?? false,
            roles: raw.needs?.roles ?? false,
            segmentation: raw.needs?.segmentation ?? false,
            passCount: raw.needs?.passCount ?? 0,
            libraryKinds: raw.needs?.libraryKinds ?? [],
        },
        estimatedTokens: raw.estimatedTokens ?? 0,
        contentDigest: raw.contentDigest ?? '',
        warnings: raw.warnings ?? [],
    };
}

function normalizePart(part: Partial<IrPart>): IrPart {
    if (!part.type || part.type === 'text') {
        const text = part as Partial<IrTextPart>;
        return { type: 'text', text: text.text ?? '', cacheBoundary: text.cacheBoundary ?? false };
    }
    const media = part as Partial<IrMediaPart>;
    return {
        type: media.type as MediaPartType,
        name: media.name ?? '',
        purpose: media.purpose ?? 'context',
        controlType: media.controlType ?? null,
        strength: media.strength ?? null,
        ref: media.ref ?? null,
        library: media.library ?? null,
        resourceId: media.resourceId ?? null,
    };
}

/** The media parts of a compile result, in render order. */
export function mediaParts(ir: IntermediateRepresentation): IrMediaPart[] {
    return ir.messages.flatMap((m) => m.parts.filter(isMediaPart));
}

/**
 * The representation to resolve for a media part when the author set none:
 * the viewing proxy where the model only looks at the media, the original where the
 * output is built from its pixels or samples.
 */
export function defaultAcceptsFor(purpose: MediaPurpose | null | undefined): Accepts {
    switch (purpose) {
        case 'source':
        case 'mask':
        case 'control':
        case 'first_frame':
        case 'last_frame':
        case 'voice':
        case 'driving_audio':
            return 'original';
        case 'context':
        case 'reference':
        case 'subject':
        case 'style':
        default:
            return 'proxy';
    }
}
