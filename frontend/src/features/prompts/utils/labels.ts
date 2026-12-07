/**
 * Enum → i18n key mappings for the prompt editor.
 *
 * Every union in the v2 wire contract is spelled `snake_case` (it comes from a
 * Python `StrEnum`), while i18n keys are `SCREAMING_SNAKE`. Mapping through an
 * explicit table rather than upper-casing the value keeps a missing translation a
 * visible `t()` miss instead of a silently reasonable-looking key, and the
 * `satisfies Record<Union, string>` on each table makes adding a backend enum
 * member a type error here rather than a blank chip at runtime.
 */

import type {
  CapabilityFacet,
  CapabilityRequirements,
  EnforcementMode,
  HistoryPolicyKind,
  InputModality,
  InvocationMode,
  OnUnsupported,
  OutputModality,
  PiiPolicy,
  PromptCategory,
  SchemaRenderAs,
  SegmentContentType,
  SegmentRole,
  SlotSourceBinding,
  SlotType,
} from '../types';

export const INPUT_MODALITIES = [
  'text',
  'image',
  'video',
  'audio',
  'file',
] as const satisfies readonly InputModality[];

export const OUTPUT_MODALITIES = [
  'text',
  'image',
  'video',
  'audio',
  'json',
  'timecoded_segments',
] as const satisfies readonly OutputModality[];

/** The categories an author can choose from. */
export const PROMPT_CATEGORIES = [
  'chat',
  'completion',
  'vision',
  'image_gen',
  'video_gen',
  'audio',
  'embedding',
  'tool',
  'video_analysis',
] as const satisfies readonly PromptCategory[];

export const SEGMENT_ROLES = [
  'system',
  'user',
  'assistant',
  'tool',
  'none',
] as const satisfies readonly SegmentRole[];

export const SEGMENT_CONTENT_TYPES = [
  'text',
  'image_ref',
  'video_ref',
  'audio_ref',
  'file_ref',
  'json_schema',
  'schema_ref',
  'entity_ref',
  'output_contract',
] as const satisfies readonly SegmentContentType[];

export const SCHEMA_RENDER_AS = [
  'json_schema_verbatim',
  'natural_language_summary',
  'example_instance',
] as const satisfies readonly SchemaRenderAs[];

export const SLOT_TYPES = [
  'string',
  'number',
  'boolean',
  'array',
  'object',
] as const satisfies readonly SlotType[];

export const SLOT_SOURCE_BINDINGS = [
  'user_input',
  'agent_context',
  'conversation_history',
  'tool_output',
  'static',
] as const satisfies readonly SlotSourceBinding[];

export const PII_POLICIES = ['allow', 'redact', 'reject'] as const satisfies readonly PiiPolicy[];

export const ENFORCEMENT_MODES = [
  'native_structured_output',
  'native_tool_schema',
  'prompt_instructed',
  'post_hoc_validate',
  'segment_definition_array',
] as const satisfies readonly EnforcementMode[];

export const ON_UNSUPPORTED = [
  'reject_destination',
  'degrade_to_prompt_instruction',
  'validate_and_retry',
] as const satisfies readonly OnUnsupported[];

export const INVOCATION_MODES = [
  'single_shot',
  'agent_step',
  'workflow_node',
  'chat_turn',
] as const satisfies readonly InvocationMode[];

export const HISTORY_POLICY_KINDS = [
  'none',
  'full',
  'windowed',
  'summarized',
] as const satisfies readonly HistoryPolicyKind[];

/** Ordered for display; the keys are the wire facet names sent to `?capability=`. */
export const CAPABILITY_FACETS = [
  'needsRoles',
  'needsToolUse',
  'needsMultimodal',
  'needsStreaming',
  'needsJsonOutput',
  'needsTimeBasedSegmentation',
  'needsEntityAnchor',
] as const satisfies readonly CapabilityFacet[];

// Key tables

const CATEGORY_KEYS = {
  chat: 'CATEGORY.CHAT',
  completion: 'CATEGORY.COMPLETION',
  vision: 'CATEGORY.VISION',
  image_gen: 'CATEGORY.IMAGE_GEN',
  video_gen: 'CATEGORY.VIDEO_GEN',
  audio: 'CATEGORY.AUDIO',
  embedding: 'CATEGORY.EMBEDDING',
  tool: 'CATEGORY.TOOL',
  video_analysis: 'CATEGORY.VIDEO_ANALYSIS',
} satisfies Record<PromptCategory, string>;

const ROLE_KEYS = {
  system: 'ROLE.SYSTEM',
  user: 'ROLE.USER',
  assistant: 'ROLE.ASSISTANT',
  tool: 'ROLE.TOOL',
  none: 'ROLE.NONE',
} satisfies Record<SegmentRole, string>;

const CONTENT_TYPE_KEYS = {
  text: 'CONTENT_TYPE.TEXT',
  image_ref: 'CONTENT_TYPE.IMAGE_REF',
  video_ref: 'CONTENT_TYPE.VIDEO_REF',
  audio_ref: 'CONTENT_TYPE.AUDIO_REF',
  file_ref: 'CONTENT_TYPE.FILE_REF',
  json_schema: 'CONTENT_TYPE.JSON_SCHEMA',
  schema_ref: 'CONTENT_TYPE.SCHEMA_REF',
  entity_ref: 'CONTENT_TYPE.ENTITY_REF',
  output_contract: 'CONTENT_TYPE.OUTPUT_CONTRACT',
} satisfies Record<SegmentContentType, string>;

const RENDER_AS_KEYS = {
  json_schema_verbatim: 'RENDER_AS.JSON_SCHEMA_VERBATIM',
  natural_language_summary: 'RENDER_AS.NATURAL_LANGUAGE_SUMMARY',
  example_instance: 'RENDER_AS.EXAMPLE_INSTANCE',
} satisfies Record<SchemaRenderAs, string>;

const SLOT_TYPE_KEYS = {
  string: 'SLOT_TYPE.STRING',
  number: 'SLOT_TYPE.NUMBER',
  boolean: 'SLOT_TYPE.BOOLEAN',
  array: 'SLOT_TYPE.ARRAY',
  object: 'SLOT_TYPE.OBJECT',
} satisfies Record<SlotType, string>;

const SOURCE_BINDING_KEYS = {
  user_input: 'SOURCE_BINDING.USER_INPUT',
  agent_context: 'SOURCE_BINDING.AGENT_CONTEXT',
  conversation_history: 'SOURCE_BINDING.CONVERSATION_HISTORY',
  tool_output: 'SOURCE_BINDING.TOOL_OUTPUT',
  static: 'SOURCE_BINDING.STATIC',
} satisfies Record<SlotSourceBinding, string>;

const PII_POLICY_KEYS = {
  allow: 'PII_POLICY.ALLOW',
  redact: 'PII_POLICY.REDACT',
  reject: 'PII_POLICY.REJECT',
} satisfies Record<PiiPolicy, string>;

const ENFORCEMENT_MODE_KEYS = {
  native_structured_output: 'ENFORCEMENT.NATIVE_STRUCTURED_OUTPUT',
  native_tool_schema: 'ENFORCEMENT.NATIVE_TOOL_SCHEMA',
  prompt_instructed: 'ENFORCEMENT.PROMPT_INSTRUCTED',
  post_hoc_validate: 'ENFORCEMENT.POST_HOC_VALIDATE',
  segment_definition_array: 'ENFORCEMENT.SEGMENT_DEFINITION_ARRAY',
} satisfies Record<EnforcementMode, string>;

const ON_UNSUPPORTED_KEYS = {
  reject_destination: 'ON_UNSUPPORTED.REJECT_DESTINATION',
  degrade_to_prompt_instruction: 'ON_UNSUPPORTED.DEGRADE_TO_PROMPT_INSTRUCTION',
  validate_and_retry: 'ON_UNSUPPORTED.VALIDATE_AND_RETRY',
} satisfies Record<OnUnsupported, string>;

const INVOCATION_MODE_KEYS = {
  single_shot: 'INVOCATION.SINGLE_SHOT',
  agent_step: 'INVOCATION.AGENT_STEP',
  workflow_node: 'INVOCATION.WORKFLOW_NODE',
  chat_turn: 'INVOCATION.CHAT_TURN',
} satisfies Record<InvocationMode, string>;

const HISTORY_POLICY_KEYS = {
  none: 'HISTORY.NONE',
  full: 'HISTORY.FULL',
  windowed: 'HISTORY.WINDOWED',
  summarized: 'HISTORY.SUMMARIZED',
} satisfies Record<HistoryPolicyKind, string>;

const INPUT_MODALITY_KEYS = {
  text: 'MODALITY.TEXT',
  image: 'MODALITY.IMAGE',
  video: 'MODALITY.VIDEO',
  audio: 'MODALITY.AUDIO',
  file: 'MODALITY.FILE',
} satisfies Record<InputModality, string>;

// `text`/`image`/`video`/`audio` intentionally reuse the input keys — the label is
// the same word, and duplicating it would let the two translations drift.
const OUTPUT_MODALITY_KEYS = {
  text: 'MODALITY.TEXT',
  image: 'MODALITY.IMAGE',
  video: 'MODALITY.VIDEO',
  audio: 'MODALITY.AUDIO',
  json: 'MODALITY.JSON',
  timecoded_segments: 'MODALITY.TIMECODED_SEGMENTS',
} satisfies Record<OutputModality, string>;

const CAPABILITY_KEYS = {
  needsRoles: 'CAPABILITY.NEEDS_ROLES',
  needsToolUse: 'CAPABILITY.NEEDS_TOOL_USE',
  needsMultimodal: 'CAPABILITY.NEEDS_MULTIMODAL',
  needsStreaming: 'CAPABILITY.NEEDS_STREAMING',
  needsJsonOutput: 'CAPABILITY.NEEDS_JSON_OUTPUT',
  needsTimeBasedSegmentation: 'CAPABILITY.NEEDS_TIME_BASED_SEGMENTATION',
  needsEntityAnchor: 'CAPABILITY.NEEDS_ENTITY_ANCHOR',
} satisfies Record<keyof CapabilityRequirements, string>;

// Lookups

export const categoryLabelKey = (value: PromptCategory): string => CATEGORY_KEYS[value];
export const roleLabelKey = (value: SegmentRole): string => ROLE_KEYS[value];
export const contentTypeLabelKey = (value: SegmentContentType): string => CONTENT_TYPE_KEYS[value];
export const renderAsLabelKey = (value: SchemaRenderAs): string => RENDER_AS_KEYS[value];
export const slotTypeLabelKey = (value: SlotType): string => SLOT_TYPE_KEYS[value];
export const sourceBindingLabelKey = (value: SlotSourceBinding): string =>
  SOURCE_BINDING_KEYS[value];
export const piiPolicyLabelKey = (value: PiiPolicy): string => PII_POLICY_KEYS[value];
export const enforcementModeLabelKey = (value: EnforcementMode): string =>
  ENFORCEMENT_MODE_KEYS[value];
export const onUnsupportedLabelKey = (value: OnUnsupported): string => ON_UNSUPPORTED_KEYS[value];
export const invocationModeLabelKey = (value: InvocationMode): string =>
  INVOCATION_MODE_KEYS[value];
export const historyPolicyLabelKey = (value: HistoryPolicyKind): string =>
  HISTORY_POLICY_KEYS[value];
export const capabilityLabelKey = (value: CapabilityFacet): string => CAPABILITY_KEYS[value];
export const inputModalityLabelKey = (value: InputModality): string => INPUT_MODALITY_KEYS[value];
export const outputModalityLabelKey = (value: OutputModality): string =>
  OUTPUT_MODALITY_KEYS[value];

/**
 * Content types that carry a media URL rather than a template body.
 *
 * A media segment's URL is usually a slot reference (`{{image_url}}`) resolved at
 * render time, which is why the editor still allows `{{...}}` in the field.
 */
export const MEDIA_CONTENT_TYPES: readonly SegmentContentType[] = [
  'image_ref',
  'video_ref',
  'audio_ref',
  'file_ref',
];

export function isMediaContentType(value: SegmentContentType): boolean {
  return MEDIA_CONTENT_TYPES.includes(value);
}
