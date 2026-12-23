/**
 * TypeScript types for the Nodes Service API.
 *
 * These types match the camelCase field names returned by the backend API
 * (serialized via Pydantic BaseResponse with alias_generator=to_camel).
 */

// Enums / String Unions

/**
 * The 9 intent-based node categories matching backend NodeCategory enum.
 *
 * `third_party_integration`: tenant-configured external services that
 * fetch/enrich data into the pipeline. Egress/sink nodes wait for the parked
 * Output category; send-email remains flow.
 */
export type NodeCategory =
  | 'trigger'
  | 'media_processing'
  | 'content_analysis'
  | 'content_generation'
  | 'data_transformation'
  | 'review'
  | 'entities'
  | 'asset_operations'
  | 'collections'
  | 'third_party_integration'
  | 'flow';

/** How a node executes at runtime. */
export type ExecutionPattern =
  'lambda' | 'ecs_fargate' | 'aws_batch' | 'agentcore' | 'task_token' | 'eventbridge';

/** Lambda memory/timeout profiles. */
export type LambdaProfile = 'API' | 'API_PARALLEL' | 'BACKGROUND' | 'HEAVY';

/** All supported field descriptor types. */
export type FieldType =
  | 'text'
  | 'textarea'
  | 'number'
  | 'select'
  | 'multiselect'
  | 'boolean'
  | 'slider'
  | 'color'
  | 'file'
  | 'json'
  | 'code'
  | 'variable'
  | 'group'
  | 'conditional'
  | 'keyvalue'
  | 'array'
  | 'integration_reference'
  // Custom reference/config field types rendered by dedicated field components
  // (see NodeForm FieldRenderer). Included so FieldRenderer needn't cast.
  | 'agent_reference'
  | 'prompt_reference'
  | 'prompt_slots'
  | 'model_reference'
  | 'representation_type'
  | 'canvas_node_reference'
  | 'conditional_branch_rules';

// Select Option

/** Option for select/multiselect fields. */
export interface SelectOption {
  value: string;
  label: string;
}

// Field Descriptors (discriminated union on `type`)

/** Declarative visibility predicate for a field. */
export interface FieldVisibilityPredicate {
  /** Sibling field name whose value gates this field's visibility. */
  field: string;
  /** This field is shown only when the sibling field's value strictly equals this. */
  equals?: string | number | boolean;
  /** …or is one of these (a field that applies to several modes). */
  in?: (string | number | boolean)[];
}

/** Common fields shared by all field descriptors. */
export interface BaseFieldDescriptor {
  name: string;
  type: FieldType;
  label: string;
  required: boolean;
  description?: string | null;
  placeholder?: string | null;
  /** Default value; the seeder derives the schema's `default` from it. */
  default?: unknown;
  /**
   * How the value arrives. `config` (default) renders a form control;
   * `wired` never does — it arrives from upstream via an expression and the
   * settings form hides it; `either` renders a control that may be wired.
   */
  inputMode?: 'config' | 'wired' | 'either';
  /** The schema type is widened with null. */
  nullable?: boolean;
  /** Verbatim JSON Schema for the value when the type alone is not the whole truth. */
  valueSchema?: Record<string, unknown>;
  /** Optional declarative visibility — show this field only when the predicate holds. */
  visibleWhen?: FieldVisibilityPredicate;
  /**
   * Face flag: when true the manifest declares this field renders on
   * the node face as a compact editable chip. The config
   * panel remains the home for `face: false` fields.
   */
  face?: boolean;
  /*
   * Node settings panel keys. Optional: only versions released with
   * the panel's manifest contract carry them, and the panel falls back for the rest
   * Conditions and derived specs arrive as served data and are
   * validated where they are used (`utils/nodeConditions.ts`), so they stay `unknown`
   * here rather than claiming a shape the wire has not been checked against.
   */
  /** One help line, at most 90 characters. Absent: the first sentence of `description`. */
  help?: string | null;
  /** The id of the node `sections` entry this optional parameter sits in. */
  section?: string | null;
  /** Required while this condition holds. */
  requiredWhen?: unknown;
  /** While this condition is false the parameter is a read-only "Not used" fact. */
  appliesWhen?: unknown;
  /** The reason shown on the "Not used" fact. */
  notApplicableReason?: string | null;
  /** The value is computed from the configuration (`DerivedSpec`), never chosen. */
  derived?: unknown;
  /** Binds the parameter to the chosen model's embedding capabilities. */
  modelCapability?: { field: string; key: string } | null;
  /** This boolean changes whether the step fails; one sentence per value. */
  decidesFailure?: { whenTrue: string; whenFalse: string } | null;
}

export interface TextFieldDescriptor extends BaseFieldDescriptor {
  type: 'text';
}

export interface TextAreaFieldDescriptor extends BaseFieldDescriptor {
  type: 'textarea';
}

export interface NumberFieldDescriptor extends BaseFieldDescriptor {
  type: 'number';
  /** Whole numbers only (schema type `integer`). */
  integer?: boolean;
  min?: number | null;
  max?: number | null;
  step?: number | null;
}

export interface SelectFieldDescriptor extends BaseFieldDescriptor {
  type: 'select';
  options: SelectOption[];
  /**
   * Options fetched at edit time instead of `options` (`api:/<path>?…`). The
   * source may carry a sibling's value as `{sibling}` and fill siblings from the
   * chosen option with `sets=target:key` (see useApiFieldOptions).
   */
  optionsSource?: string;
  /** The sibling whose value scopes `optionsSource`; changing it clears this field. */
  dependsOn?: string;
  /** `false`: the options are suggestions and another value is legitimate. */
  optionsStrict?: boolean;
}

export interface MultiselectFieldDescriptor extends BaseFieldDescriptor {
  type: 'multiselect';
  options: SelectOption[];
  /**
   * Dynamic options source identifier. Format accepted by the UI layer
   * is one of: ``"catalog"``, ``"api:/<path>"``, or ``"dynamic:<fieldName>"``.
   *
   * When present, the UI resolves the options from the referenced source
   * instead of the static ``options`` array.
   */
  optionsSource?: string;
  /**
   * Name of a sibling field whose current value determines which options
   * are available in this field. Enables cascading select behaviour
   * (e.g. category → subcategory).
   */
  dependsOn?: string;
}

export interface BooleanFieldDescriptor extends BaseFieldDescriptor {
  type: 'boolean';
}

export interface SliderFieldDescriptor extends BaseFieldDescriptor {
  type: 'slider';
  min: number;
  max: number;
  step: number;
}

export interface ColorFieldDescriptor extends BaseFieldDescriptor {
  type: 'color';
}

export interface FileFieldDescriptor extends BaseFieldDescriptor {
  type: 'file';
  accept?: string | null;
  maxSizeMb?: number | null;
}

export interface JsonFieldDescriptor extends BaseFieldDescriptor {
  type: 'json';
}

export interface CodeFieldDescriptor extends BaseFieldDescriptor {
  type: 'code';
  language: string;
}

export interface VariableFieldDescriptor extends BaseFieldDescriptor {
  type: 'variable';
}

export interface GroupFieldDescriptor extends BaseFieldDescriptor {
  type: 'group';
  children: NodeFieldDescriptor[];
}

export interface ConditionalFieldDescriptor extends BaseFieldDescriptor {
  type: 'conditional';
  condition: Record<string, unknown>;
  thenFields: NodeFieldDescriptor[];
  elseFields: NodeFieldDescriptor[];
}

export interface KeyValueFieldDescriptor extends BaseFieldDescriptor {
  type: 'keyvalue';
}

/** A list value; edited as JSON unless a dedicated control exists for `items`. */
export interface ArrayFieldDescriptor extends BaseFieldDescriptor {
  type: 'array';
  items?: 'text' | 'number' | 'integer' | 'boolean' | 'object' | null;
  minItems?: number | null;
  maxItems?: number | null;
}

/**
 * Tenant integration picker. Stores the selected
 * integrationId; the Deploy Lambda resolves it to a secretArn at deploy
 * time (fail closed on unresolvable/inactive references).
 *
 * The manifest's snake_case keys (`integration_type`, `auth_methods`,
 * `help_url`) arrive camelCased by the Nodes API, like every other key here.
 */
export interface IntegrationReferenceFieldDescriptor extends BaseFieldDescriptor {
  type: 'integration_reference';
  /** Optional IntegrationType filter for the picker (e.g. "openai"). */
  integrationType?: string | null;
  /**
   * Provider the bound integration must be for (e.g. "europeana"). The deploy
   * refuses an integration whose provider differs (INTEGRATION_PROVIDER_MISMATCH);
   * one with no provider is accepted.
   */
  provider?: string | null;
  /**
   * Auth methods the node can use (e.g. ["api_key"]). The deploy refuses an
   * integration using any other method. Absent means the deploy's default.
   */
  authMethods?: string[] | null;
  /** Hosts the node may send this credential to. Informational in the UI. */
  hosts?: string[] | null;
  /** The credential is used inside the node (a signing key) and sent nowhere; `hosts` is empty. */
  localOnly?: boolean | null;
  /**
   * `node_type`: no manifest hosts. Only integrations whose `nodeTypes` include this
   * node's type are offered (and accepted at deploy); the integration's
   * `allowedHosts`, when set, decide where the credential may go.
   */
  credentialScope?: 'node_type' | null;
  /** Provider page where a tenant can obtain a key, linked from the picker. */
  helpUrl?: string | null;
}

/**
 * Custom reference/config field descriptors rendered by dedicated field
 * components (see NodeForm FieldRenderer): agent picker, prompt picker, model
 * picker, representation-type picker, and the conditional-branch-rules editor.
 * They carry no extra manifest props beyond BaseFieldDescriptor at this layer;
 * component-specific config (e.g. `capability` on model_reference) is read
 * defensively in the renderer.
 */
export interface AgentReferenceFieldDescriptor extends BaseFieldDescriptor {
  type: 'agent_reference';
}

export interface PromptReferenceFieldDescriptor extends BaseFieldDescriptor {
  type: 'prompt_reference';
}

/**
 * A node's prompt `slots` map, generated from the bound prompt's declaration
 * (see PromptSlotsField). `promptField` names the sibling `prompt_reference`
 * field it reads (default `prompt`).
 */
export interface PromptSlotsFieldDescriptor extends BaseFieldDescriptor {
  type: 'prompt_slots';
  promptField?: string;
}

export interface ModelReferenceFieldDescriptor extends BaseFieldDescriptor {
  type: 'model_reference';
  /** Optional capability filter for the model picker (e.g. "chat"). */
  capability?: string;
}

export interface RepresentationTypeFieldDescriptor extends BaseFieldDescriptor {
  type: 'representation_type';
}

/**
 * Reference to another node ON THE SAME CANVAS, by instance id
 * (`map-items.processor.node_instance_id`). Rendered as a picker over the
 * canvas' own nodes rather than free text — see CanvasNodeReferenceField.
 */
export interface CanvasNodeReferenceFieldDescriptor extends BaseFieldDescriptor {
  type: 'canvas_node_reference';
}

export interface ConditionalBranchRulesFieldDescriptor extends BaseFieldDescriptor {
  type: 'conditional_branch_rules';
}

/** Discriminated union of all field descriptor types. */
export type NodeFieldDescriptor =
  | TextFieldDescriptor
  | TextAreaFieldDescriptor
  | NumberFieldDescriptor
  | SelectFieldDescriptor
  | MultiselectFieldDescriptor
  | BooleanFieldDescriptor
  | ArrayFieldDescriptor
  | SliderFieldDescriptor
  | ColorFieldDescriptor
  | FileFieldDescriptor
  | JsonFieldDescriptor
  | CodeFieldDescriptor
  | VariableFieldDescriptor
  | GroupFieldDescriptor
  | ConditionalFieldDescriptor
  | KeyValueFieldDescriptor
  | IntegrationReferenceFieldDescriptor
  | AgentReferenceFieldDescriptor
  | PromptReferenceFieldDescriptor
  | PromptSlotsFieldDescriptor
  | ModelReferenceFieldDescriptor
  | RepresentationTypeFieldDescriptor
  | CanvasNodeReferenceFieldDescriptor
  | ConditionalBranchRulesFieldDescriptor;

// Connection Models

/** A single input or output connection handle. */
export interface NodeConnection {
  name: string;
  /**
   * Derived mirror of `kinds` + `shape` (backend `derived_types`). Still sent, and
   * still read by the connection validator; nothing authors it.
   */
  types?: string[];
  /** What the port carries — the closed vocabulary (config/handleKinds). */
  kinds?: string[];
  /** Named payload identity, compared only when both sides declare one. */
  shape?: string | null;
  label?: string | null;
  description?: string | null;
  required?: boolean;
  maxConnections?: number;
  /** Outputs only: the fields a consumer may reference in `{{nodes.…}}`. */
  outputSchema?: OutputFieldSchema[];
  /** snake_case as the catalog row stores it. */
  output_schema?: OutputFieldSchema[];
  /** Outputs only: the configurations in which this port can fire (a node condition). */
  firesWhen?: unknown;
}

/** One field reachable under `{{nodes.<alias>.output.<path>}}`. */
export interface OutputFieldSchema {
  path: string;
  type: string;
  description: string;
  example?: string | null;
}

/** Typed connection handles for a node. */
export interface NodeConnections {
  inputs: NodeConnection[];
  outputs: NodeConnection[];
  /**
   * Raw dynamic-output spec from the catalog (e.g. conditional-branch emits one
   * output handle per rule). The API returns `connections` as a passthrough
   * dict, so this arrives in snake_case (`dynamic_outputs`); the camelCase
   * alias is accepted too. Parse with `parseDynamicOutputSpec` before use.
   */
  dynamic_outputs?: unknown;
  dynamicOutputs?: unknown;
}

// IAM / Migration Models

export interface IamStatement {
  effect: string;
  actions: string[];
  resources: string[];
}

export interface IamPolicy {
  statements: IamStatement[];
}

export interface FieldTransform {
  oldName: string;
  newName?: string | null;
  transform?: string | null;
}

export interface MigrationFrom {
  version: string;
  automatic: boolean;
  renameFields: Record<string, string>;
  addFields: Record<string, unknown>;
  removeFields: string[];
  convertFields: FieldTransform[];
}

// API Response Types

/** Compact type for list endpoints (GET /nodes). */
/** Authored text by locale: `{ fr: { 'parameters.model.help': '…' } }`. */
export type NodeTranslations = Record<string, Record<string, string>>;

export interface NodeSummary {
  nodeId: string;
  category: NodeCategory;
  title: string;
  /** The newest version's one-line summary. */
  summary?: string;
  description: string;
  /** What the list shows, by locale: the title, summary, description and port text. */
  summaryTranslations?: NodeTranslations;
  icon: string;
  latestVersion: string;
  deprecated: boolean;
  deprecationMessage?: string | null;
  executionPattern: string;
  tags: string[];
  updatedAt: string;
  /** Connection handles from the latest version, included for eager hydration on drop. */
  connections?: NodeConnections;
}

/** Full type for detail endpoints (GET /nodes/{nodeId}, versions). */
/** What a node needs from the run's subject asset (manifest `consumes`). */
export interface NodeConsumes {
  subject?: 'none' | 'optional' | 'required';
  /** Ordered: the first purpose the asset has wins. */
  accepts?: string[];
}

/** A prompt variable the node fills itself (manifest `supplied_variables`). */
export interface NodeSuppliedVariable {
  name: string;
  type?: string;
  purpose?: string;
}

/** One pipeline-state slot a node declares (manifest `state.pipeline[]`). */
export interface NodeStateSlot {
  slot: string;
  access: 'read' | 'read_write';
  sensitive?: boolean;
  /** Used only when the pipeline keeps pipeline-scope state; never demands it. */
  optional?: boolean;
}

/**
 * Manifest `state` — which pipeline-state scopes a node uses (pipeline state spec
 * ). The pipeline maps each slot to a document with the node's
 * `state_documents` configuration; absent = the node keeps no state.
 */
export interface NodeStateDeclaration {
  trigger?: { access: 'read' } | null;
  pipeline?: NodeStateSlot[];
  step?: { access: 'read' | 'read_write'; schemaVersion?: number; sensitive?: boolean } | null;
  execution?: { access: 'read' | 'read_write' } | null;
}

/** One optional-field group a node version declares. */
export interface NodeSection {
  id: string;
  title: string;
}

export interface NodeVersion {
  nodeId: string;
  /** Absent on older catalog records = declares nothing. */
  consumes?: NodeConsumes;
  /** Variables the node supplies at run time; the canvas does not ask for them. */
  suppliedVariables?: NodeSuppliedVariable[];
  /** Pipeline-state declaration; absent or null = no state. */
  state?: NodeStateDeclaration | null;
  version: string;
  runtime: string;
  category: string;
  title: string;
  /** One line, at most 90 characters. Absent: the first sentence of `description`. */
  summary?: string;
  description: string;
  /** Ordered optional-field groups. Absent: every optional field is in "Other options". */
  sections?: NodeSection[];
  icon: string;
  executionPattern: string;
  /** The node's own sizing and what a step may choose; `null`: no node code. */
  compute?: NodeComputeInfo | null;
  maxRetries: number;
  artifactPath: string;
  connections: NodeConnections;
  /**
   * Declared once: the parameters the settings form renders and the schema derives from.
   *
   * OPTIONAL because the wire does not guarantee it, and typing it as required was the whole
   * bug: a node version record written before the `parameters` shape carries `fields` + `defaultValues` and no
   * `parameters` at all, so every consumer that trusted the type crashed on `undefined`.
   * `AINode` happened to write `?? []` and survived; the three settings call sites did not,
   * and one missing key took down the entire canvas through its error boundary.
   *
   * Keep it optional. The compiler is the only thing that will force the next call site to
   * decide what an absent shape means, and "it is always there" has already proved false
   * against a real deployment.
   */
  parameters?: NodeFieldDescriptor[];
  /**
   * The LEGACY parameter shape, still served by deployments whose node records predate the
   * migration — and by all 50 versions of at least one live deployment.
   *
   * Declared so {@link nodeVersionParameters} can adapt it instead of the settings form
   * having nothing to render. Not for direct consumption: read the effective parameters
   * through that helper, which prefers `parameters` and falls back to these.
   */
  fields?: LegacyNodeField[];
  /** Legacy companion to {@link fields}: `{ name: default }`, values as authored. */
  defaultValues?: Record<string, unknown>;
  /** Derived from `parameters` at seed time; used for client-side validation. */
  configSchema: Record<string, unknown>;
  /** The artifact-root README: long-form, living documentation for the detail panel. */
  readmeMarkdown?: string;
  /** `README.<locale>.md` by locale. */
  readmeTranslations?: Record<string, string>;
  /** The version's authored text in every locale, from its `locales/*.json`. */
  translations?: NodeTranslations;
  iamPolicy?: IamPolicy | null;
  migrationFrom?: MigrationFrom | null;
  deprecated: boolean;
  createdAt: string;
}

/** One sizing, in the words of its compute type. */
export interface ComputeSizing {
  profile?: string;
  memoryMb?: number;
  timeoutSeconds?: number;
  ephemeralMb?: number;
  vcpu?: number;
  ephemeralGb?: number | null;
  gpuCount?: number;
  gpuKind?: string | null;
}

/** A node version's `compute`, resolved by the catalog. */
export interface NodeComputeInfo {
  type: 'lambda' | 'fargate' | 'batch' | 'agentcore';
  default: ComputeSizing;
  options: Record<string, unknown>[];
}

/** Compact version info for version list endpoints. */
export interface VersionSummary {
  nodeId: string;
  version: string;
  /** When THIS environment first seeded the version (governance). */
  createdAt: string;
  /** Provenance from release.yaml: the day the version was released, and what changed. */
  releasedAt?: string;
  releaseNotes?: string;
  /** The version's authored text by locale; `release.notes` is the Change Log's. */
  translations?: NodeTranslations;
  changeKind?: 'feature' | 'fix' | 'dependency-bump' | 'breaking' | '';
  breaking?: boolean;
}

// Request / Filter Types

/** Query params for the list endpoint (GET /nodes). */
export interface NodeFilters {
  category?: NodeCategory;
  search?: string;
  deprecated?: boolean;
  /**
   * Admin opt-in: include deprecated nodes in the listing (maps to the
   * canonical `include_deprecated` query param). Deprecated nodes are
   * hidden by default.
   */
  includeDeprecated?: boolean;
  pageSize?: number;
  nextCursor?: string;
}

/**
 * Request body for PATCH /nodes/{nodeId} lifecycle updates (admin-only).
 * camelCase at the API boundary; the backend converts to snake_case.
 */
export interface UpdateNodeLifecycleRequest {
  deprecated: boolean;
  deprecationMessage?: string;
}

/** Request body for POST /nodes/check-updates. */
export interface CheckUpdatesRequest {
  nodes: Array<{ nodeId: string; version: string }>;
}

// Check-Updates Response

/** Info about a node that has a newer version available. */
export interface OutdatedNodeInfo {
  nodeId: string;
  currentVersion: string;
  latestVersion: string;
  hasBreakingChanges: boolean;
}

// ---------------------------------------------------------------------------
// Parameter helpers — the one shape, read three ways
// ---------------------------------------------------------------------------

/**
 * The parameters the settings form renders: everything except `wired` ones,
 * which arrive on the payload via an expression and never get a control.
 *
 * Accepts `undefined` and every nested collection is guarded, because both absences are
 * real. A legacy version record has no `parameters` key at all, and a `group` or
 * `conditional` descriptor can reach the client without its `children` / `thenFields` /
 * `elseFields` — the recursion used to walk straight into those and throw
 * "<x> is not iterable", which surfaces as a whole-canvas error boundary rather than an
 * empty field.
 */
export function formParameters(
  parameters: readonly NodeFieldDescriptor[] | undefined
): NodeFieldDescriptor[] {
  const out: NodeFieldDescriptor[] = [];
  for (const p of parameters ?? []) {
    if (p.inputMode === 'wired') continue;
    // Wired parameters can sit inside a group or a conditional branch too; the form
    // must not render (or submit) those any more than top-level ones.
    if (p.type === 'group') {
      out.push({ ...p, children: formParameters(p.children) });
    } else if (p.type === 'conditional') {
      out.push({
        ...p,
        thenFields: formParameters(p.thenFields),
        elseFields: formParameters(p.elseFields),
      });
    } else {
      out.push(p);
    }
  }
  return out;
}

/**
 * `{ name: default }` for every top-level parameter that declares a default —
 * the values a fresh node instance starts with (what `defaultValues` used to be).
 *
 * Tolerates an absent list for the same reason as {@link formParameters}.
 */
export function parameterDefaults(
  parameters: readonly NodeFieldDescriptor[] | undefined
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const p of parameters ?? []) {
    if (p.default !== undefined && p.default !== null) out[p.name] = p.default;
  }
  return out;
}

// ---------------------------------------------------------------------------
// Legacy compatibility — `fields` + `defaultValues` read as `parameters`
// ---------------------------------------------------------------------------

/**
 * One parameter as a legacy record describes it.
 *
 * Keys are those actually observed across every version of a live deployment (230 fields, 50
 * versions), not a guess: `supportsVariables` and `defaultValue` are the two the new shape renamed or
 * dropped, and `min` / `max` / `step` arrive as STRINGS (`"1"`, `"100"`).
 */
export interface LegacyNodeField {
  name: string;
  type: string;
  label?: string;
  required?: boolean;
  description?: string | null;
  placeholder?: string | null;
  /** The new shape renamed this to `default`. A few records already use the new name. */
  defaultValue?: unknown;
  default?: unknown;
  face?: boolean;
  options?: SelectOption[];
  optionsSource?: string;
  dependsOn?: string;
  visibleWhen?: FieldVisibilityPredicate;
  min?: unknown;
  max?: unknown;
  step?: unknown;
  /** Dropped by the new shape: it was set only in fixtures and read by nothing. */
  supportsVariables?: boolean;
  [key: string]: unknown;
}

/**
 * Legacy `type` values with no counterpart in the new shape.
 *
 * Exactly three, counted across the deployment rather than imagined: `checkbox` (7 fields),
 * `string` (8) and `object` (4). Every other legacy type is already a valid `FieldType` and
 * passes through untouched.
 *
 * `object` maps to `json` because the four that exist are free-form objects with no declared
 * properties, and `json` is the editor that can represent that honestly; `keyvalue` would
 * claim a flat string map the value is not.
 */
const LEGACY_TYPE_ALIASES: Record<string, FieldType> = {
  checkbox: 'boolean',
  string: 'text',
  object: 'json',
};

const FIELD_TYPES = new Set<string>([
  'text',
  'textarea',
  'number',
  'select',
  'multiselect',
  'boolean',
  'slider',
  'color',
  'file',
  'json',
  'code',
  'variable',
  'group',
  'conditional',
  'keyvalue',
  'array',
  'integration_reference',
  'agent_reference',
  'prompt_reference',
  'prompt_slots',
  'model_reference',
  'representation_type',
  'canvas_node_reference',
  'conditional_branch_rules',
]);

/** A control CONSTRAINT as a number, or `undefined` when it cannot be one. */
function numericConstraint(value: unknown): number | undefined {
  if (value === null || value === undefined || value === '') return undefined;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : undefined;
}

/**
 * Read a legacy `fields` + `defaultValues` pair as `parameters`.
 *
 * Exists so a deployment whose node records predate the new shape still gets a working settings form
 * rather than a notice. The alternative — refusing to render — left every node on such a
 * deployment unconfigurable, which is the same outcome as the crash this replaced, only
 * quieter.
 *
 * **Constraints are coerced; VALUES are not.** `min` / `max` / `step` become numbers because
 * they are control metadata and the legacy records carry them as strings, which the number
 * and slider controls cannot use. Defaults pass through exactly as authored — a legacy
 * `"fps": "4"` stays the string `"4"`. Coercing it to `4` would make this form save a
 * different payload than the form it replaces, and node handlers already parse what the old
 * form wrote; silently changing the type of saved configuration is not a rendering concern.
 *
 * `supportsVariables` is dropped rather than carried: the new shape removed it, and nothing reads it.
 *
 * A `type` this build does not know falls back to `text`, so an unrecognised field is still
 * editable and still saved. Dropping it would silently discard configuration on the next
 * save, which is worse than rendering it as a string.
 */
export function parametersFromLegacyFields(
  fields: readonly LegacyNodeField[] | undefined,
  defaultValues?: Record<string, unknown>
): NodeFieldDescriptor[] {
  const out: NodeFieldDescriptor[] = [];
  for (const f of fields ?? []) {
    if (!f?.name) continue;
    const declared = String(f.type ?? '');
    const type: FieldType = FIELD_TYPES.has(declared)
      ? (declared as FieldType)
      : (LEGACY_TYPE_ALIASES[declared] ?? 'text');

    // `default` wins over `defaultValue` (a few records already use the new name), and the
    // separate `defaultValues` map is the last resort — it is where most legacy defaults
    // actually live.
    const fallback = defaultValues?.[f.name];
    const declaredDefault = f.default !== undefined ? f.default : f.defaultValue;
    const value = declaredDefault !== undefined ? declaredDefault : fallback;

    const descriptor: Record<string, unknown> = {
      name: f.name,
      type,
      label: f.label ?? f.name,
      required: Boolean(f.required),
    };
    if (f.description != null) descriptor.description = f.description;
    if (f.placeholder != null) descriptor.placeholder = f.placeholder;
    if (value !== undefined) descriptor.default = value;
    if (f.face !== undefined) descriptor.face = f.face;
    if (f.visibleWhen) descriptor.visibleWhen = f.visibleWhen;
    if (f.options) descriptor.options = f.options;
    if (f.optionsSource) descriptor.optionsSource = f.optionsSource;
    if (f.dependsOn) descriptor.dependsOn = f.dependsOn;

    const min = numericConstraint(f.min);
    const max = numericConstraint(f.max);
    const step = numericConstraint(f.step);
    if (min !== undefined) descriptor.min = min;
    if (max !== undefined) descriptor.max = max;
    if (step !== undefined) descriptor.step = step;

    out.push(descriptor as unknown as NodeFieldDescriptor);
  }
  return out;
}

/**
 * The parameters to render for a version, whichever shape it arrived in.
 *
 * THE read path for every consumer. `parameters` when the record has it, the adapted legacy
 * `fields` otherwise, and an empty list when there is genuinely nothing — so no call site has
 * to know that two shapes exist, and none of them can forget the fallback the way three of
 * them forgot the guard.
 */
export function nodeVersionParameters(
  nodeVersion: Pick<NodeVersion, 'parameters' | 'fields' | 'defaultValues'> | null | undefined
): NodeFieldDescriptor[] {
  if (!nodeVersion) return [];
  if (nodeVersion.parameters?.length) return nodeVersion.parameters;
  if (nodeVersion.fields?.length) {
    return parametersFromLegacyFields(nodeVersion.fields, nodeVersion.defaultValues);
  }
  return [];
}
