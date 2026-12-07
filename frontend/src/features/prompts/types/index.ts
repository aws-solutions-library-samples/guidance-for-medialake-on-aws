/**
 * Prompt Service v2 — domain types (frontend wire shapes).
 *
 * These mirror `backend/src/prompts/api/models.py` one-for-one (camelCase on the
 * wire, snake_case in the domain). Two properties of that contract shape this
 * file and must survive any edit:
 *
 * 1. **Embedded JSON Schemas stay opaque.** `jsonSchema`, `inputSchema`,
 *    `fields`, and `resolvedOutputSchema` are `Record<string, unknown>` because
 *    the backend never case-converts their inner keys. A typed mirror would
 *    invite camelCasing an author's `snake_case` property names.
 * 2. **Slots and template variables are disjoint**. A template
 *    variable is an import-time structural substitution frozen at publish; a
 *    slot is a render-time value injection. `/compile` accepts *only* slots —
 *    the request schema is strict, so sending `variables` is a 422, not a
 *    silently empty render.
 */

import type { BaseEntity } from '@/shared/api';

// Enums / unions — mirror the domain StrEnums in prompts/domain/models.py

/** Catalog lifecycle. `deprecated` is set by the service, never by the UI. */
export type PromptStatus = 'draft' | 'active' | 'deprecated' | 'archived';
export type PromptVersionStatus = 'published' | 'deprecated';

/**
 * What the prompt is *for*. Derived by the backend from content at save/publish
 * time — never asserted by the author — so it is read-only in the UI.
 */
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

export type InputModality = 'text' | 'image' | 'video' | 'audio' | 'file';
export type OutputModality = 'text' | 'image' | 'video' | 'audio' | 'json' | 'timecoded_segments';

/** `none` exists for destinations with no role concept (image/video models). */
export type SegmentRole = 'system' | 'user' | 'assistant' | 'tool' | 'none';

export type SegmentContentType =
  | 'text'
  | 'image_ref'
  | 'video_ref'
  | 'audio_ref'
  | 'file_ref'
  | 'json_schema'
  | 'schema_ref'
  | 'entity_ref'
  /** Renders the prompt's own outputContract into the prompt (via renderAs). */
  | 'output_contract';

/** How a `schema_ref` segment is materialized into the rendered prompt. */
export type SchemaRenderAs =
  'json_schema_verbatim' | 'natural_language_summary' | 'example_instance';

/** Where a slot's value comes from at render time. */
export type SlotSourceBinding =
  'user_input' | 'agent_context' | 'conversation_history' | 'tool_output' | 'static';

export type PiiPolicy = 'allow' | 'redact' | 'reject';
export type SlotType = 'string' | 'number' | 'boolean' | 'array' | 'object';

/**
 * How output conformance is obtained from the destination.
 * `segment_definition_array` is Pegasus-only — the capability gate rejects any
 * destination that cannot honour it.
 */
export type EnforcementMode =
  | 'native_structured_output'
  | 'native_tool_schema'
  | 'prompt_instructed'
  | 'post_hoc_validate'
  | 'segment_definition_array';

/** What to do when the chosen destination cannot honour `enforcementMode`. */
export type OnUnsupported =
  'reject_destination' | 'degrade_to_prompt_instruction' | 'validate_and_retry';

export type InvocationMode = 'single_shot' | 'agent_step' | 'workflow_node' | 'chat_turn';
export type HistoryPolicyKind = 'none' | 'full' | 'windowed' | 'summarized';

/** Period selector accepted by `GET /prompts/{id}/usage`. */
export type UsagePeriod = '1d' | '7d' | '30d' | '90d';

// Shared value objects

/**
 * A MAJOR-pinned reference to a Schema Service BLOCK.
 *
 * Two fields, not three: V1's `typedSchema` existed because a schema's identity was its mount
 * location, so the typed sub-collection was part of the address. A V2 block id is globally
 * unique and carries its own plane, so there is nothing left for it to disambiguate.
 */
export interface SchemaRef {
  blockId: string;
  major: number;
}

/** A named visual-entity anchor — "the woman in red is `subject`". */
export interface EntityRef {
  name: string;
  mediaType?: string;
  mediaUrl?: string;
  description?: string;
}

/**
 * One ordered segment of a prompt. Which optional fields matter
 * depends on `contentType`: `schemaRef` + `renderAs` for `schema_ref`,
 * `jsonSchema` for `json_schema`, `mediaUrl` for the `*_ref` media types, and
 * `entityRefs` for `entity_ref`.
 */
export interface PromptSegment {
  segmentId: string;
  role: SegmentRole;
  contentType: SegmentContentType;
  templateBody: string;
  order: number;
  /** Guard expression; the segment is dropped from the IR when it is falsy. */
  conditional?: string | null;
  cacheable?: boolean;
  schemaRef?: SchemaRef | null;
  renderAs?: SchemaRenderAs | null;
  entityRefs?: EntityRef[];
  mediaUrl?: string | null;
  /** Opaque author-authored JSON Schema — inner keys are NOT case-converted. */
  jsonSchema?: Record<string, unknown> | null;
}

/**
 * An import-time structural substitution.
 *
 * `substituteInto` is a pointer into the content tree, so a template variable
 * can rewrite *structure* — not just interpolate text. `frozen` means the value
 * is sealed into the published version, which is why `/compile` refuses to
 * accept template variables from a caller.
 */
export interface TemplateVariable {
  name: string;
  substituteInto: string;
  value?: unknown;
  description?: string;
  required?: boolean;
  frozen?: boolean;
}

/** A render-time value injection, referenced in a segment as `{{name}}`. */
export interface PromptSlot {
  name: string;
  type: SlotType;
  sourceBinding: SlotSourceBinding;
  piiPolicy: PiiPolicy;
  required?: boolean;
  default?: unknown;
  description?: string;
  maxLength?: number | null;
  maxTokens?: number | null;
  allowedValues?: unknown[] | null;
  min?: number | null;
  max?: number | null;
  minItems?: number | null;
  maxItems?: number | null;
}

/** One Pegasus-style segment definition. */
/** The Schema Service block a segment definition extracts into, by namespace. */
export interface SchemaBinding {
  namespace: string;
  /** Optional on a draft; publish pins the newest active major. */
  major?: number | null;
  /** Set by publish. */
  blockId?: string | null;
}

/** The model-facing instruction for one block field, and each vocabulary value's meaning. */
export interface FieldGuidance {
  description?: string;
  values?: Record<string, string>;
}

export interface SegmentDefinition {
  name: string;
  prompt?: string;
  /**
   * Opaque field-shape map — property names are the author's. DERIVED from
   * `schemaBinding` + `fieldGuidance` for a bound definition.
   */
  fields?: Record<string, unknown>;
  timeRanges?: Array<Record<string, unknown>>;
  maxTokens?: number | null;
  schemaBinding?: SchemaBinding | null;
  /** Keyed by the block's payload names, in extraction order. */
  fieldGuidance?: Record<string, FieldGuidance | string>;
  /** `partition` tiles the whole source; `sparse` covers only what matches. */
  coverage?: SegmentCoverage;
}

/** How a timeline's segments cover the source. The model-facing rule is generated. */
export type SegmentCoverage = 'sparse' | 'partition';

/**
 * Where segment times come from: the video model itself (TwelveLabs Pegasus), or a
 * timed transcript's cues read by a text model.
 */
export type SegmentTimeSource = 'video_model' | 'transcript_cues';

/**
 * The prompt's output-conformance contract.
 *
 * `passCount` is gated: it is a cost multiplier over the whole media, so a
 * contract above the tenant threshold is rejected with `PROMPTS-022`.
 */
export interface OutputContract {
  schemaRef?: SchemaRef | null;
  /** Opaque JSON Schema — inner keys are NOT case-converted. */
  jsonSchema?: Record<string, unknown> | null;
  enforcementMode: EnforcementMode;
  onUnsupported: OnUnsupported;
  passCount: number;
  segmentDefinitions?: SegmentDefinition[];
  timeSource?: SegmentTimeSource;
}

/** How prior turns are folded in at render time. */
export interface HistoryPolicy {
  kind: HistoryPolicyKind;
  window?: number | null;
}

/** A tool the prompt expects the destination to expose. */
export interface ToolBinding {
  name: string;
  description?: string;
  /** Opaque JSON Schema — inner keys are NOT case-converted. */
  inputSchema?: Record<string, unknown> | null;
  schemaRef?: SchemaRef | null;
}

/** How the prompt expects to be invoked. */
export interface InvocationContext {
  invocationMode: InvocationMode;
  historyPolicy: HistoryPolicy;
  toolBindings?: ToolBinding[];
  /**
   * A guardrail is tenant-local, so a portable prompt declares the requirement
   * with a `$placeholder`; it surfaces in `awaitingBindings` on compile.
   */
  guardrailRef?: string | null;
}

export interface ModalityIo {
  input: InputModality[];
  output: OutputModality[];
}

/**
 * What the prompt structurally requires of a destination.
 *
 * Always derived, never authored: a prompt cannot claim it does not need what it
 * plainly uses. The Models Service applies these as the capability gate.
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

/** The capability facet names accepted by `GET /prompts?capability=`. */
export type CapabilityFacet = keyof CapabilityRequirements;

// Content (shared by drafts and published versions)

/**
 * The editable body of a prompt.
 *
 * `capabilityRequirements` is the only derived-only field: it is computed from the
 * content at save and publish so a prompt can never claim it does not need what it
 * plainly uses. Everything else, `category` and `modalityIo` included, is authored.
 */
export interface PromptContent {
  category: PromptCategory;
  modalityIo: ModalityIo;
  capabilityRequirements: CapabilityRequirements;
  segments: PromptSegment[];
  templateVariables: TemplateVariable[];
  slots: PromptSlot[];
  outputContract?: OutputContract | null;
  invocationContext: InvocationContext;
  metadata: Record<string, unknown>;
}

/**
 * The writable subset of {@link PromptContent} accepted by `PUT .../draft`.
 *
 * Everything except `capabilityRequirements`. The request model forbids unknown
 * keys, so including that one would be a 422; omitting any of the others is a full
 * replace back to its default, which is why the editor round-trips them all.
 *
 * `category` and `modalityIo` are required, matching the server: they have no
 * default there because the body is a full replace, and a guessed value would
 * silently re-categorise the prompt or empty the modality lists the derived
 * capabilities are read from.
 */
export type DraftContentInput = Pick<PromptContent, 'category' | 'modalityIo'> &
  Partial<
    Pick<
      PromptContent,
      | 'segments'
      | 'templateVariables'
      | 'slots'
      | 'outputContract'
      | 'invocationContext'
      | 'metadata'
    >
  >;

/** The subset of content that is meaningfully diffable/viewable in the UI. */
export type ComparableContent = Pick<
  PromptContent,
  'segments' | 'templateVariables' | 'slots' | 'outputContract' | 'invocationContext'
> & {
  category?: PromptCategory;
  modalityIo?: ModalityIo;
};

// Catalog entity

/**
 * Catalog metadata for a prompt. Extends {@link BaseEntity} so it can drive
 * `createResourceHooks`. `tenantId` comes from `BaseEntity` but is never sent on
 * the wire (the server strips it); the UI never reads it.
 */
export interface Prompt extends BaseEntity {
  promptId: string;
  name: string;
  /** URL-safe, derived from `name`; unique per tenant. */
  slug: string;
  description?: string;
  category: PromptCategory;
  tags: string[];
  modalityIo: ModalityIo;
  capabilityRequirements: CapabilityRequirements;
  latestPublishedVersion?: number | null;
  aliases: Record<string, number>;
  status: PromptStatus;
  owner: string;
  teamId?: string | null;
  createdBy?: string;
  updatedBy?: string;
  scheduledPurgeAt?: string | null;
}

/** `GET /prompts` list item — a subset of {@link Prompt}. */
export type PromptSummary = Omit<
  Prompt,
  'tenantId' | 'createdAt' | 'createdBy' | 'updatedBy' | 'description' | 'scheduledPurgeAt'
> & { updatedAt: string };

// Draft / Version

export interface PromptDraft extends PromptContent {
  promptId: string;
  /** The published version this draft was branched from, if any. */
  baseVersion?: number | null;
  /** Echoed back in `If-Unmodified-Since-Version` for the optimistic lock. */
  updatedAt: string;
  updatedBy: string;
}

export interface PromptVersion extends PromptContent {
  promptId: string;
  version: number;
  status: PromptVersionStatus;
  releaseNotes?: string;
  deprecationMessage?: string | null;
  releasedAt?: string;
  publishedBy?: string;
  createdAt?: string;
  createdBy?: string;
}

// Validation

/**
 * One validation error or warning. `segmentId` anchors the issue to a segment
 * card in the editor; `line`/`column` are 1-based positions inside its body and
 * are absent for issues that are not positional (a bad slot declaration).
 */
export interface ValidationIssue {
  code: string;
  message: string;
  field?: string | null;
  segmentId?: string | null;
  line?: number | null;
  column?: number | null;
}

export interface DraftValidation {
  valid: boolean;
  errors: ValidationIssue[];
  warnings: ValidationIssue[];
}

/** `PUT /prompts/{id}/draft` returns the saved draft plus its validation. */
export interface SaveDraftResult {
  draft: PromptDraft;
  validation: DraftValidation;
}

// Compile — the IR contract with the Models Service

/**
 * One provider-agnostic content part.
 *
 * No provider field names appear here by design. If this ever grows a
 * `source.bytes` or an `imageUrl`, the Prompt/Models boundary has leaked.
 */
export interface IrPart {
  type: SegmentContentType;
  text?: string | null;
  mediaUrl?: string | null;
  mediaType?: string | null;
  entityName?: string | null;
  /** Opaque JSON Schema — inner keys are NOT case-converted. */
  jsonSchema?: Record<string, unknown> | null;
  cacheable?: boolean;
}

export interface IrMessage {
  role: SegmentRole;
  parts: IrPart[];
}

export interface IntermediateRepresentation {
  messages: IrMessage[];
  entityAnchors: EntityRef[];
  estimatedTokens: number;
}

export interface ToolDefinition {
  name: string;
  description?: string;
  /** Opaque JSON Schema — property names are the tool author's. */
  inputSchema: Record<string, unknown>;
}

/** One unresolved binding the caller must supply before invocation. */
export interface AwaitingBinding {
  bindingType: string;
  placeholder: string;
  substituteInto?: string | null;
  required: boolean;
  description?: string;
}

/**
 * What `/compile` returns. The Models Service reads this and nothing else about
 * the prompt: it selects a destination, applies the gates against its own
 * catalog, translates the IR to wire format, and normalizes the response.
 */
/**
 * What `POST /prompts/{ref}/bindings/validate` returns — a consumer's slot NAMES
 * checked against the prompt's declaration, plus the declaration itself so an
 * editor can build the binding form from it. `resolvedAgainst: 'draft'` means the
 * prompt has no published version yet and its draft stood in.
 */
export interface BindingValidation {
  promptId: string;
  slug: string;
  version?: number | null;
  alias?: string | null;
  resolvedAgainst: 'version' | 'draft';
  valid: boolean;
  slots: PromptSlot[];
  unknownSlots: string[];
  missingRequiredSlots: string[];
  modalityIo: ModalityIo;
  capabilityRequirements: CapabilityRequirements;
  outputContract?: OutputContract | null;
}

export interface CompileResult {
  promptId: string;
  version: number;
  alias?: string | null;
  category: PromptCategory;
  modalityIo: ModalityIo;
  capabilityRequirements: CapabilityRequirements;
  ir: IntermediateRepresentation;
  toolDefinitions: ToolDefinition[];
  outputContract?: OutputContract | null;
  /** Compiled Draft 2020-12 schema the response must conform to — verbatim. */
  resolvedOutputSchema?: Record<string, unknown> | null;
  awaitingBindings: AwaitingBinding[];
  invocationContext: InvocationContext;
  /** Slots whose values were redacted by their `piiPolicy` before rendering. */
  redactedSlots: string[];
}

/** One caller-supplied prior turn, folded in per the prompt's history policy. */
export interface HistoryTurn {
  role: SegmentRole;
  text: string;
}

// Aliases

export interface AliasMutationResult {
  promptId: string;
  alias: string;
  version: number | null;
  previousVersion?: number | null;
  updatedAt?: string;
}

// Usage

export interface UsageSummary {
  totalExecutions: number;
  successfulExecutions: number;
  failedExecutions: number;
  totalTokens: number;
  promptTokens: number;
  completionTokens: number;
  avgLatencyMs: number;
}

export interface UsageBucket {
  executions: number;
}

export interface UsageDailyPoint {
  date: string;
  executions: number;
  totalTokens: number;
}

export interface PromptUsage {
  promptId: string;
  period: string;
  summary: UsageSummary;
  /** Keyed by version number (as a string) — keys are data, not field names. */
  byVersion: Record<string, UsageBucket>;
  /** Keyed by execution source (`pipeline`, `models_service`, `agent`, `test`). */
  bySource: Record<string, UsageBucket>;
  dailyTrend: UsageDailyPoint[];
}

// Requests / filters

/** Backend sort keys (`infra/repositories.py::_apply_sort`). */
export type PromptSort = 'updatedAt' | 'createdAt' | 'name';

/**
 * Catalog facets. Deliberately modality- and capability-shaped, not
 * provider-shaped: a caller asks "what consumes video?", never "what is a
 * Bedrock prompt?" — the destination belongs to the Models Service.
 */
export interface PromptFilters {
  q?: string;
  category?: PromptCategory;
  inputModality?: InputModality;
  outputModality?: OutputModality;
  /** A single `CapabilityRequirements` key; an unknown facet is a 400. */
  capability?: CapabilityFacet;
  /** Comma-separated tag list (the backend splits on `,`). */
  tags?: string;
  status?: PromptStatus;
  /** `'me'` resolves to the caller server-side, or an explicit owner id. */
  owner?: string;
  sort?: PromptSort;
  [key: string]: string | undefined;
}

export interface CreatePromptInput {
  name: string;
  description?: string;
  tags?: string[];
  teamId?: string | null;
  draft?: DraftContentInput;
}

/**
 * `PATCH /prompts/{id}` — catalog metadata only. Content belongs to the draft
 * (which has its own optimistic lock), and category/modalities are derived, so
 * neither is settable here.
 */
export interface UpdatePromptInput {
  name?: string;
  description?: string;
  tags?: string[];
}

/**
 * Body for `POST /prompts/{id}/compile` and `.../draft/compile`.
 *
 * Only `slots` — template variables are frozen into the published version, so
 * accepting them at invocation would let a caller alter published structure.
 */
export interface CompileInput {
  alias?: string;
  version?: number;
  slots?: Record<string, unknown>;
  history?: HistoryTurn[];
}
