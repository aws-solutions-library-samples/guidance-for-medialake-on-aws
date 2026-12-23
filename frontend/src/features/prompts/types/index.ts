/**
 * Prompt Service v3 — frontend types.
 *
 * Mirrors `backend/src/prompts/api/models.py` (the wire is camelCase). A prompt is one
 * **body** (Handlebars-style template) plus typed, purpose-tagged **variables**; a
 * `segmentation` prompt holds **definitions** instead of a body. Versions are
 * semantic (`MAJOR.MINOR.PATCH`), labels move between them, and a pipeline binds
 * to a range (`^2`), a label or an exact version.
 *
 */

import type { BaseEntity } from '@/shared/api';

// ─── Enumerations ─────────────────────────────────────────────────────

export type PromptType = 'standard' | 'segmentation';
export type Produces = 'text' | 'json' | 'image' | 'video' | 'audio';
export type PromptStatus = 'active' | 'archived';

export type VariableType =
  | 'text'
  | 'number'
  | 'boolean'
  | 'list'
  | 'json'
  | 'image'
  | 'video'
  | 'audio'
  | 'file'
  | 'voice'
  | 'character'
  | 'style';

export const MEDIA_VARIABLE_TYPES: readonly VariableType[] = ['image', 'video', 'audio', 'file'];
export const LIBRARY_VARIABLE_TYPES: readonly VariableType[] = ['voice', 'character', 'style'];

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
export type Accepts = 'proxy' | 'original';
export type TimeSource = 'video_model' | 'transcript_cues';
export type Coverage = 'sparse' | 'partition';
export type Bump = 'major' | 'minor' | 'patch';
export type InputModality = 'text' | 'image' | 'video' | 'audio' | 'file';
export type UsagePeriod = '1d' | '7d' | '30d' | '90d' | '365d';

// ─── Content ──────────────────────────────────────────────────────────

export interface MediaCount {
  min: number;
  max: number;
}

export interface PromptVariable {
  name: string;
  type: VariableType;
  required: boolean;
  description: string;
  default?: unknown;
  allowedValues?: unknown[] | null;
  min?: number | null;
  max?: number | null;
  maxLength?: number | null;
  purpose?: MediaPurpose | null;
  controlType?: ControlType | null;
  count?: MediaCount | null;
  strength?: number | null;
  accepts?: Accepts | null;
  window?: number | null;
}

export interface SchemaRef {
  blockId: string;
  major: number;
}

export interface PromptOutput {
  /** Inline JSON Schema. */
  schema?: Record<string, unknown> | null;
  /** A Schema Service block major. */
  block?: SchemaRef | null;
  strict: boolean;
}

export interface VoiceSettings {
  stability?: number | null;
  similarity?: number | null;
  style?: number | null;
  speed?: number | null;
}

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

export interface Recommended {
  model?: ModelRef | null;
  settings: PromptSettings;
}

export interface SegmentDuration {
  min?: number | null;
  max?: number | null;
}

export interface SchemaBinding {
  namespace: string;
  major?: number | null;
  blockId?: string | null;
}

export interface FieldGuidance {
  description: string;
  values: Record<string, string>;
}

export interface DefinitionField {
  name: string;
  type: string;
  description: string;
  enum?: unknown[] | null;
  items?: Record<string, unknown> | null;
}

export interface SegmentDefinition {
  id: string;
  description: string;
  coverage: Coverage;
  timeRanges: Record<string, unknown>[];
  /** Image variable names (purpose `reference`) this definition attaches as `<@name>`. */
  referenceImages: string[];
  fields: DefinitionField[];
  schemaBinding?: SchemaBinding | null;
  fieldGuidance: Record<string, FieldGuidance>;
}

/** The editable content of a prompt — what `PUT /draft` sends and every version holds. */
export interface PromptContent {
  promptType: PromptType;
  variables: PromptVariable[];
  cache: 'auto' | 'off';
  recommended?: Recommended | null;
  body: string;
  produces: Produces;
  output?: PromptOutput | null;
  timeSource: TimeSource;
  instructions?: string | null;
  segmentDuration?: SegmentDuration | null;
  definitions: SegmentDefinition[];
}

export function emptyContent(promptType: PromptType = 'standard'): PromptContent {
  return {
    promptType,
    variables: [],
    cache: 'auto',
    recommended: null,
    body: '',
    produces: 'text',
    output: null,
    timeSource: 'video_model',
    instructions: null,
    segmentDuration: null,
    definitions: [],
  };
}

// ─── Catalog ──────────────────────────────────────────────────────────

export interface PromptNeeds {
  inputModalities: InputModality[];
  mediaByPurpose: Record<string, number>;
  inlineReferences: boolean;
  jsonOutput: boolean;
  roles: boolean;
  segmentation: boolean;
  passCount: number;
  libraryKinds: string[];
}

export interface PromptDerived {
  inputModalities: InputModality[];
  produces: Produces;
  needs: PromptNeeds;
}

export interface Prompt extends BaseEntity {
  promptId: string;
  name: string;
  slug: string;
  description: string;
  promptType: PromptType;
  tags: string[];
  derived: PromptDerived;
  latestVersion?: string | null;
  latestByMajor: Record<string, string>;
  labels: Record<string, string>;
  status: PromptStatus;
  archived: boolean;
  owner: string;
  teamId?: string | null;
  sourceTemplateId?: string | null;
  sourceTemplateVersion?: string | null;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
  scheduledPurgeAt?: string | null;
  nameRevision: number;
  previousNames: string[];
}

export type PromptSummary = Pick<
  Prompt,
  | 'promptId'
  | 'name'
  | 'slug'
  | 'description'
  | 'promptType'
  | 'tags'
  | 'derived'
  | 'latestVersion'
  | 'labels'
  | 'status'
  | 'archived'
  | 'owner'
  | 'teamId'
  | 'updatedAt'
>;

export interface PromptDraft extends PromptContent {
  promptId: string;
  baseVersion?: string | null;
  updatedAt: string;
  updatedBy: string;
}

export interface PromptVersion extends PromptContent {
  promptId: string;
  version: string;
  bump: Bump;
  name: string;
  slug: string;
  releaseNotes: string;
  publishedAt: string;
  publishedBy: string;
  contentDigest: string;
  signatureDigest: string;
  sourceTemplateVersion?: string | null;
}

// ─── Validation / publish ─────────────────────────────────────────────

export interface ValidationIssue {
  code: string;
  message: string;
  field?: string | null;
  definitionId?: string | null;
  line?: number | null;
  column?: number | null;
}

export interface DetectedVariable {
  name: string;
  usages: string[];
  nested: Record<string, string[]>;
  declared: boolean;
}

export interface DraftValidation {
  valid: boolean;
  errors: ValidationIssue[];
  warnings: ValidationIssue[];
  detectedVariables: DetectedVariable[];
}

export interface SaveDraftResult {
  draft: PromptDraft;
  validation: DraftValidation;
}

export interface PromptBinding {
  promptId: string;
  pipelineId: string;
  nodeId: string;
  pipelineName: string;
  promptRef: string;
  range?: string | null;
  label?: string | null;
  version?: string | null;
  model?: Record<string, unknown> | null;
  updatedAt: string;
}

export interface PublishChange {
  bump: Bump;
  message: string;
  field: string;
}

export interface PublishPreview {
  bump: Bump;
  nextVersion: string;
  changes: PublishChange[];
  bindingsOnOlderMajors: PromptBinding[];
  labels: Record<string, string>;
}

export interface PublishInput {
  releaseNotes?: string;
  bump?: Bump;
  moveLabels?: string[];
}

export interface LabelsResult {
  promptId: string;
  labels: Record<string, string>;
}

// ─── Compile (the IR) ─────────────────────────────────────────────────

export type IrRole = 'system' | 'user' | 'assistant' | 'tool';

export interface IrPart {
  type: 'text' | 'image' | 'video' | 'audio' | 'file' | 'voice' | 'character' | 'style';
  text?: string | null;
  cacheBoundary?: boolean | null;
  name?: string | null;
  purpose?: string | null;
  controlType?: string | null;
  strength?: number | null;
  ref?: {
    kind: string;
    assetId?: string | null;
    accepts?: string | null;
    url?: string | null;
  } | null;
  library?: { collectionId: string; kind: string } | null;
  resourceId?: string | null;
}

export interface IrMessage {
  role: IrRole;
  parts: IrPart[];
}

export interface IntermediateRepresentation {
  messages: IrMessage[];
}

export interface CompileResult {
  promptId: string;
  version?: string | null;
  draft: boolean;
  label?: string | null;
  range?: string | null;
  name: string;
  slug: string;
  promptType: PromptType;
  produces: Produces;
  ir: IntermediateRepresentation;
  segmentation?: {
    timeSource: TimeSource;
    segmentDuration?: SegmentDuration | null;
    definitions: SegmentDefinition[];
  } | null;
  output?: { resolvedSchema?: Record<string, unknown> | null; strict: boolean } | null;
  settings: PromptSettings;
  recommendedModel?: ModelRef | null;
  needs: PromptNeeds;
  estimatedTokens: number;
  contentDigest: string;
  warnings: ValidationIssue[];
}

/** One of `version` | `label` | `range`; none means the newest major. */
export interface PromptReference {
  version?: string;
  label?: string;
  range?: string;
}

export interface BindingValidation {
  promptId: string;
  slug: string;
  version?: string | null;
  label?: string | null;
  range?: string | null;
  resolvedAgainst: string;
  valid: boolean;
  promptType: PromptType;
  produces: Produces;
  variables: PromptVariable[];
  unknownVariables: string[];
  missingRequiredVariables: string[];
  needs: PromptNeeds;
  recommended?: Recommended | null;
  output?: PromptOutput | null;
  updateAvailable: boolean;
}

// ─── Usage ────────────────────────────────────────────────────────────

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
  period: UsagePeriod;
  summary: UsageSummary;
  byVersion: Record<string, UsageBucket>;
  /** `pipeline` | `models_service` | `agent` | `chat` | `test`. */
  bySource: Record<string, UsageBucket>;
  dailyTrend: UsageDailyPoint[];
}

// ─── Catalog inputs ───────────────────────────────────────────────────

export type PromptSort = 'updatedAt' | 'createdAt' | 'name';

export interface PromptFilters {
  q?: string;
  promptType?: PromptType;
  tags?: string[];
  /** Model alias or provider model id a prompt recommends / works with. */
  worksWith?: string;
  owner?: 'mine' | 'all';
  archived?: boolean;
  sort?: PromptSort;
  pageSize?: number;
  cursor?: string;
}

export interface CreatePromptInput {
  name: string;
  slug?: string;
  description?: string;
  tags?: string[];
  teamId?: string | null;
  promptType?: PromptType;
  draft?: Partial<PromptContent>;
}

export interface UpdatePromptInput {
  name?: string;
  description?: string;
  tags?: string[];
}

export interface CompileInput {
  reference?: PromptReference;
  draft?: boolean;
  variables?: Record<string, unknown>;
}

/** A playground run, kept client-side so the author can revisit and compare. */
export interface PlaygroundRun {
  id: string;
  at: string;
  model: { aliasId?: string; providerId?: string; providerModelId?: string; label: string };
  variables: Record<string, unknown>;
  compiled?: CompileResult;
  status: 'running' | 'queued' | 'succeeded' | 'failed';
  jobId?: string;
  result?: Record<string, unknown>;
  error?: string;
  usage?: Record<string, number>;
  cost?: { totalCost: number | null; currency: string } | null;
  latencyMs?: number;
}
