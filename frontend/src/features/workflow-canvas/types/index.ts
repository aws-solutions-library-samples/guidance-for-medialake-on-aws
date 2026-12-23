import type { DeploymentStatusValue } from '../store/deploymentSlice';
import type { PresetOrigin } from '../api/presetTypes';

// Node configuration interface
export interface NodeConfig {
  type: string;
  category: NodeCategory;
  icon: string;
  color: string;
  label: string;
  description: string;
  inputs: HandleConfig[];
  outputs: HandleConfig[];
  fields: FieldConfig[];
  isAgent?: boolean;
  dynamicOutputs?: boolean;
  defaultDynamicOutputs?: DynamicOutput[];
  /** Dynamic output specification for nodes like conditional-branch. */
  dynamicOutputSpec?: import('../utils/dynamicOutputs').DynamicOutputSpec;
}

// Handle configuration
export interface HandleConfig {
  id: string;
  type: HandleType;
  label: string;
  /**
   * Derived mirror of the handle contract (`kinds` + `shape`), kept because the
   * connection validator and several tests read it. Authored nowhere.
   */
  dataTypes: string[];
  /** What the port carries — the closed vocabulary (config/handleKinds). */
  kinds?: string[];
  /** Named payload identity, compared only when both sides declare one. */
  shape?: string | null;
  /** Human description of what flows here. */
  description?: string | null;
  /** Outputs only: the fields a consumer may reference. */
  outputSchema?: { path: string; type: string; description: string; example?: string | null }[];
  /** Whether this handle must be connected for a valid pipeline. */
  required?: boolean;
  /** Max inbound connections allowed (-1 = unlimited). */
  maxConnections?: number;
}

// Handle types with colors
export type HandleType =
  | 'input'
  | 'output'
  | 'trigger'
  | 'image'
  | 'text'
  | 'data'
  | 'audio'
  | 'video'
  | 'vector'
  | 'json'
  | 'file'
  | 'media'
  | 'error'
  | 'any';

// Field configuration
export interface FieldConfig {
  id: string;
  label: string;
  type: FieldType;
  exposed: boolean;
  options?: SelectOption[];
  placeholder?: string;
  default?: unknown;
  min?: number;
  max?: number;
  step?: number;
  tools?: ToolConfig[];
}

export interface SelectOption {
  value: string;
  label: string;
}

export interface ToolConfig {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
}

export interface DynamicOutput {
  id: string;
  label: string;
  matchValue: string;
}

export type FieldType =
  'select' | 'text' | 'textarea' | 'number' | 'toggle' | 'slider' | 'persona' | 'tools';

// Node categories
export type NodeCategory =
  | 'AI Models'
  | 'Data'
  | 'Transform'
  | 'Logic'
  | 'Triggers'
  | 'Integrations'
  | 'Utilities'
  | 'Agents';

// Node status
//
// `idle`, `running`, `success` and `error` are what the authoring canvas uses.
// The last three exist for a run shown on the canvas: a step Step Functions
// stopped because another branch failed (`aborted`), one that ran out of time
// (`timed_out`) and one the run never took (`skipped`). Folding those into
// `error` painted every stopped sibling of a failed branch red, so the step that
// actually failed could not be told apart from the ones that were only stopped.
export type NodeStatus =
  'idle' | 'running' | 'success' | 'error' | 'aborted' | 'timed_out' | 'skipped';

// Workflow version
export interface WorkflowVersion {
  version: number;
  versionLabel: string;
  createdAt: Date;
  createdBy: string;
  /**
   * Deployment status of this version. Uses the canonical backend status
   * vocabulary from the deployment slice (DRAFT, PROVISIONING, DEPLOYED,
   * FAILED, …) — the single source of truth shared with the live status badge.
   */
  deploymentStatus: DeploymentStatusValue;
  isLatest: boolean;
  /**
   * The version number that is actually deployed/running (from the backend
   * ``deployed_version``). Diverges from ``version`` once the canvas is edited
   * after a deploy. ``null``/undefined when the pipeline has never deployed.
   */
  deployedVersion?: number | null;
}

// Workflow metadata
export interface WorkflowMetadata {
  id: string;
  name: string;
  description?: string;
  /**
   * Team scope. `null`/`undefined` = tenant-scoped
   * (default); a team id = team-scoped. Persisted via the pipeline
   * create/update payloads on save/deploy.
   */
  teamId?: string | null;
  /**
   * Run-as: the user or team the pipeline's collection steps act as when
   * nobody started the run. `null` = the pipeline itself; `undefined` = not
   * loaded yet (nothing is sent). Persisted with the next save.
   */
  runAs?: { kind: 'user' | 'team'; id: string } | null;
  currentVersion: WorkflowVersion;
  versionHistory: WorkflowVersion[];
}

// Node data for ReactFlow - extends Record<string, unknown> for ReactFlow compatibility
/** A step's retry policy: every field unset means inherit. */
export interface StepRetryPolicy {
  maxAttempts?: number | null;
  intervalSeconds?: number | null;
  backoffRate?: number | null;
}

/** A step's compute override: its type is the node's, and only the keys a step may set. */
export interface StepComputeOverride {
  type: string;
  profile?: string | null;
  timeoutSeconds?: number | null;
  vcpu?: number | null;
  memoryMb?: number | null;
  gpu?: { count: number } | null;
}

export interface NodeData extends Record<string, unknown> {
  /** The node definition ID from the catalog (e.g. `image-generation`). */
  nodeId: string;
  /** The pinned version of the node definition (e.g. `v1.2.0`). */
  version: string;
  type: string;
  label: string;
  config: NodeConfig;
  fieldValues: Record<string, unknown>;
  status: NodeStatus;
  dynamicOutputs?: DynamicOutput[];
  /**
   * Per-INSTANCE "show on node" overrides for config fields (ComfyUI-style
   * on-node widgets). The manifest's `face: true` is the default; an entry here
   * wins for this node only, so one operator can promote the field they tune
   * without changing the shipped manifest or every other instance.
   *
   * `{ copy_mode: true, timeout_seconds: false }` — absent means "use the
   * manifest default". Persisted through the serializer as the internal
   * `configuration.__faceOverrides` key.
   */
  faceOverrides?: Record<string, boolean>;
  /** The step's own retry policy; a field left out inherits. */
  retryPolicy?: StepRetryPolicy | null;
  /** The step's compute override, in the node's compute type, with its time limit. */
  compute?: StepComputeOverride | null;
  /** A note on the step, at most 280 characters. */
  note?: string | null;
  /**
   * The range the save resolves this step's version from (`~<version>`). Set when a
   * version update stages a new version on every step of the type, so the save resolves
   * one range per type; absent means the server's default, `~<version>`.
   */
  versionRange?: string;
  /**
   * Replay-only overlay meta: compact `type@version` + node
   * run duration shown under the label in Visual Replay. Absent in edit/live
   * authoring; set by ExecutionReplayCanvas.
   */
  replayMeta?: {
    typeVersion?: string;
    durationLabel?: string;
    /** Honest reuse labeling — the step was reused. */
    reused?: boolean;
    /** The producing execution id ("reused from" provenance). */
    reusedFromExecutionId?: string;
    /**
     * Fan-out rollup, e.g. "5 chunks" or "2 / 5 chunks" while scrubbing.
     * Set on a map node and on the node it runs per chunk — the processor is
     * one node on canvas but ran once per chunk, and without this it reads as
     * a single ordinary step.
     */
    fanOutLabel?: string;
    /** Long-form explanation of the fan-out count, for the chip's title. */
    fanOutTitle?: string;
    /**
     * This is the step the run failed at — as opposed to a step that was only
     * stopped because of it. Renders the "Failed here" tag.
     */
    rootFailure?: boolean;
    /** Display name of the step whose failure stopped this one, for the tooltip. */
    stoppedBy?: string;
  };
  /**
   * Preset provenance — which preset this instance was configured from.
   *
   * Pure lineage: it has no effect on execution, and the authoritative config is
   * always `fieldValues`. It powers the provenance chip and its "preset updated —
   * review?" nudge, and is round-tripped by `pipelineSerializer` as the four
   * `sourcePreset*` keys.
   *
   * Declared here rather than left to `Record<string, unknown>` because
   * `WorkflowCanvas` was reading all four back through `as string` / `as number |
   * null` casts — the casts were load-bearing and unchecked, so a rename on either
   * side of the serializer would have compiled fine and silently dropped
   * provenance.
   *
   * `null` is meaningful and distinct from `undefined`: the canvas writes `null` to
   * CLEAR provenance (a preset was un-applied) and `undefined` to leave it alone.
   */
  sourcePresetId?: string | null;
  sourcePresetVersion?: string | null;
  sourcePresetRevision?: number | null;
  sourcePresetOrigin?: PresetOrigin | null;
}

// Node Form Registry Types (new system)

// Re-export all field config types from the new registry system
// Note: FieldConfig is exported as RegistryFieldConfig to avoid conflict with existing FieldConfig
export {
  type FieldType as RegistryFieldType,
  type FieldOption,
  type BaseFieldConfig,
  type StringFieldConfig,
  type NumberFieldConfig,
  type BooleanFieldConfig,
  type SelectFieldConfig,
  type ArrayFieldConfig,
  type NestedFormFieldConfig,
  type CodeFieldConfig,
  type DateTimeFieldConfig,
  type ColorFieldConfig,
  type FileFieldConfig,
  type GroupFieldConfig,
  type FieldConfig as RegistryFieldConfig,
  isStringField,
  isSelectField,
  hasAsyncOptions,
  isArrayField,
  isNestedFormField,
  isCodeField,
} from './fieldConfig.types';

// Re-export all node form definition types from the new registry system
// Note: NodeConfig from nodeFormDefinition.types is exported as NodeFormConfig to avoid conflict
export {
  type NodeCategory as RegistryNodeCategory,
  type MediaType,
  type FormLayoutType,
  type FormSection,
  type FormLayout,
  type ConnectionSpec,
  type NodeConnections,
  type NodeConfig as NodeFormConfig,
  type MigrationConfig,
  type VersionAlias,
  type VersionMetadata,
  type NodeFormDefinition,
  type NodeRegistry,
  type NodePaletteItem,
  hasMigration,
  isDeprecated,
  hasValidationSchema,
} from './nodeFormDefinition.types';
