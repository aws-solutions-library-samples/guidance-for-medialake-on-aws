/**
 * Pipeline Types
 * TypeScript interfaces for the Pipelines Service
 */

import type { BaseEntity } from '@/shared/api/types';

// Status Types

export type PipelineStatus =
  | 'draft'
  | 'initializing'
  | 'validating'
  | 'provisioning'
  | 'creating_resources'
  | 'processing_nodes'
  | 'building_asl'
  | 'creating_state_machine'
  | 'creating_event_rules'
  | 'finalizing'
  | 'deployed'
  | 'failed'
  | 'deleting'
  | 'deleted'
  | 'paused';

export type ExecutionStatus =
  'running' | 'succeeded' | 'failed' | 'timed_out' | 'aborted' | 'cached';

/**
 * Canonical node/step-level status — the full 8-state enum
 * the StatusPill renders. Superset of ExecutionStatus adding pending/skipped/
 * reused (execution-level omits those). Mirrors the backend NodeStatus.
 */
export type NodeStatus =
  'pending' | 'running' | 'succeeded' | 'failed' | 'skipped' | 'timed_out' | 'aborted' | 'reused';

// Configuration Sub-Types

/** A step's retry policy: a field left out inherits. */
export interface RetryPolicy {
  maxAttempts?: number | null;
  backoffRate?: number | null;
  intervalSeconds?: number | null;
}

/** A step's compute override, in its node's compute type, with the step's time limit. */
export interface StepCompute {
  type: string;
  profile?: string | null;
  timeoutSeconds?: number | null;
  vcpu?: number | null;
  memoryMb?: number | null;
  gpu?: { count: number } | null;
}

export interface NodeConfig {
  nodeType: string;
  instanceId: string;
  alias: string;
  category: string;
  executionPattern:
    | 'lambda'
    | 'ecs_fargate'
    | 'aws_batch'
    | 'agentcore'
    | 'human_approval'
    | 'eventbridge'
    | 'task_token';
  retryPolicy?: RetryPolicy | null;
  /** The step's own name; absent on an older body, whose step the canvas names by alias. */
  label?: string | null;
  compute?: StepCompute | null;
  /** Reserved: where the step runs. Only `home` this release. */
  site?: string | null;
  note?: string | null;
  /** Parameter name → shown on the node face; keys are parameter names, kept verbatim. */
  faceOverrides?: Record<string, boolean> | null;
  position?: { x: number; y: number };
  configuration?: Record<string, unknown>;
  version?: string;
  /** The range the save resolves `version` from; the server defaults it to `~<version>`. */
  versionRange?: string;
  /** Preset provenance — lineage only; deploy/validation ignore it. */
  sourcePresetId?: string | null;
  sourcePresetVersion?: string | null;
  sourcePresetRevision?: number | null;
  sourcePresetOrigin?: string | null;
  /** Block provenance — lineage only; the canvas groups by `blockInstanceId`. */
  sourceBlockId?: string | null;
  sourceBlockVersion?: string | null;
  blockInstanceId?: string | null;
  blockMemberId?: string | null;
  blockPresetId?: string | null;
  /**
   * Event facts a TRIGGER copies into the run: `param → detail path` (`window_id`,
   * `range.start`). Names are snake_case data and round-trip verbatim (never camelCased).
   */
  eventParams?: Record<string, string> | null;
  /** @deprecated Use `configuration` instead. Kept for backward compat with older API responses. */
  parameters?: Record<string, unknown>;
}

export interface EdgeConfig {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string;
  targetHandle?: string;
  dataType?: string;
  /**
   * Whether this inbound edge is the target node's PRIMARY input.
   *
   * Load-bearing for any node with more than one input. The ASL generator orders
   * a node's `input_sources` "primary edges first, then topological order of the
   * source node", and the node middleware drives `inputs.data` from
   * `input_sources[0]` — so losing this flag silently hands a multi-input node
   * the wrong upstream as its primary input. Measured: dropping it on
   * `normalize-partition -> merge-onscreen-names` made the frames lane the
   * primary, so the transcript analysis never arrived, the merged output carried
   * no `items`, and the downstream collect-entities failed with
   * "no items at sourcePath='' listPath='items'" — every step before it green.
   *
   * Declared here because the canvas must ROUND-TRIP it: templates ship it, and a
   * Save that omits it rewrites every edge as non-primary.
   */
  isPrimary?: boolean;
}

export interface TriggerConfig {
  nodeInstanceId: string;
  eventPattern: Record<string, unknown>;
  source: string;
}

export interface PipelineVariable {
  name: string;
  type: 'string' | 'number' | 'boolean';
  defaultValue?: unknown;
  description?: string;
  constraints?: Record<string, unknown>;
}

export interface VariableDefinition {
  name: string;
  type: 'string' | 'number' | 'boolean';
  defaultValue?: string | number | boolean;
  validations?: {
    min?: number;
    max?: number;
    enum?: string[];
    pattern?: string;
  };
}

export type ResolutionLayer = 'runtime' | 'pipeline_env' | 'workspace_env' | 'default';

export interface EnvironmentOverride {
  variableName: string;
  value: string | number | boolean;
}

export interface PipelineEnvironment {
  name: string;
  slug: string;
  overrides: EnvironmentOverride[];
  promotionSources: string[];
}

// Environment Truth + Promotion

/** One alias with environment truth: env → alias → served version + gap. */
export interface EnvironmentAlias {
  alias: string;
  version: number;
  environment: string | null;
  updatedAt?: string | null;
  /** How many versions this alias trails the newest ("N behind" nudge). */
  versionsBehind: number;
}

export interface PipelineAliasesResponse {
  pipelineId: string;
  latestVersion: number;
  aliases: EnvironmentAlias[];
}

/** Server-evaluated promotionSource guard result — rendered, never computed. */
export interface PromotionGuard {
  allowed: boolean;
  code: string | null;
  reason: string;
  sourceEnvironment: string | null;
  targetEnvironment: string;
  promotionSources: string[];
}

/** Per-variable before/after across source → target environment. */
export interface VariableOverrideDelta {
  name: string;
  before: string | number | boolean | null;
  beforeLayer: 'override' | 'default';
  after: string | number | boolean | null;
  afterLayer: 'override' | 'default';
  changed: boolean;
}

/** Server-known blast-radius facts for a promotion. */
export interface PromotionBlastRadius {
  active: boolean;
  status: PipelineStatus | string | null;
  triggerCount: number;
  lambdaCount: number;
  bufferedEventCount: number | null;
}

/** Structured definition diff (VersionDiffEngine shape). */
export interface DefinitionChanges {
  nodes: { added: string[]; removed: string[]; modified: string[] };
  edges: { added: string[]; removed: string[]; modified: string[] };
  settings: { changed: Record<string, { old: unknown; new: unknown }> };
}

/** A side whose version row holds no graph (an audit row, an unwritten version 1). */
export interface DefinitionNotRecorded {
  graph: 'not_recorded';
  side: 'old' | 'new' | 'both';
}

export type DefinitionDiff = DefinitionChanges | DefinitionNotRecorded;

export function isDiffRecorded(diff: DefinitionDiff): diff is DefinitionChanges {
  return !('graph' in diff);
}

/** ONE server-composed response for the promote flow. */
export interface PromotionPreview {
  pipelineId: string;
  targetEnvironment: string;
  targetAlias: string | null;
  currentVersion: number | null;
  candidateVersion: number;
  sourceEnvironment: string | null;
  guard: PromotionGuard;
  definitionDiff: DefinitionDiff;
  variableOverrides: VariableOverrideDelta[];
  blastRadius: PromotionBlastRadius;
}

export interface PipelineConfiguration {
  nodes: NodeConfig[];
  edges: EdgeConfig[];
  triggers?: TriggerConfig[];
  variables?: PipelineVariable[];
  settings?: Record<string, unknown>;
}

// Pipeline Entity

/** Who a pipeline's collection steps act as when nobody started the run. */
export interface PipelineRunAs {
  kind: 'user' | 'team';
  id: string;
}

export interface Pipeline extends BaseEntity {
  pipelineId: string;
  name: string;
  description: string;
  status: PipelineStatus;
  active: boolean;
  bufferedEventCount?: number | null;
  configuration: PipelineConfiguration;
  currentVersion: number;
  /** The version that is actually deployed/running; null if never deployed. */
  deployedVersion?: number | null;
  createdBy?: string;
  teamId?: string;
  /**
   * The user or team this pipeline's collection steps act as when nobody
   * started the run; null when it acts as itself. A run a person starts always
   * acts as that person.
   */
  runAs?: PipelineRunAs | null;
  projectId?: string;
  ownerId?: string;
  /** The template this pipeline was created from, if any (null = hand-built). */
  sourceTemplateId?: string | null;
  /** Region where the pipeline executes (satellite region) */
  executionRegion?: string;
  /** Account ID where the pipeline executes */
  executionAccountId?: string;
  /** Satellite ID this pipeline is associated with */
  satelliteId?: string;
  /** Environment truth: env → alias → served version + gap. */
  environmentAliases?: EnvironmentAlias[];
  /** Governance tags — tenant-scoped, normalized lowercase. */
  tags?: string[];
  /** Nodes in the pipeline's graph, precomputed at index time. */
  nodeCount?: number;
  /**
   * The `nodeType@version` pairs this pipeline pins, precomputed at index time
   * (e.g. `['transcribe@1.0.0']`).
   *
   * The list needs node versions to answer "is a node update available", and the
   * list payload deliberately omits the full `configuration` — so this compact
   * projection is the list's only source for that question. Empty for any
   * document indexed before the field existed (until a re-save or reindex
   * backfills it), which reads as "no node updates known" rather than a wrong
   * count.
   */
  nodeVersions?: string[];
  /** How many trigger nodes the pipeline has — `triggerTypes.length`. */
  triggerCount?: number;
  /**
   * The distinct trigger node types the pipeline contains, sorted, e.g.
   * `['connector-ingest-trigger', 'schedule-trigger']`.
   *
   * Empty for any pipeline whose search document predates the field, until it is
   * re-saved or the index is backfilled — so treat empty as "unknown", not as
   * "has no triggers".
   */
  triggerTypes?: string[];
}

// CRUD Request/Response

export interface CreatePipelineInput {
  name: string;
  description?: string;
  configuration: PipelineConfiguration;
  deploy?: boolean;
  /**
   * Team scope: when set, the pipeline is team-scoped —
   * grants on it are effective only for members of the owning team. The
   * backend rejects a team the caller isn't a member of (400 PIPE_TEAM_001).
   */
  teamId?: string | null;
}

/**
 * What `POST /pipelines` and `PATCH /pipelines/{id}` return: the save's outcome, not the
 * record. The caches merge these fields into the record they hold and refetch it; they
 * never store this as the record, which would drop `configuration.settings` and the rest.
 */
export interface PipelineSaveResult {
  pipelineId: string;
  /** What the save changed: `configuration`, `presentation`, `layout`, `name`, … */
  updatedFields?: string[];
  status: PipelineStatus;
  currentVersion: number;
  deployedVersion: number | null;
  versionToken?: string;
}

export interface UpdatePipelineInput {
  name?: string;
  description?: string;
  configuration?: PipelineConfiguration;
  active?: boolean;
  /** Full-replacement governance tag list. */
  tags?: string[];
  /**
   * Team scope change — presence-based: omit to leave
   * unchanged; send an explicit `null` to clear back to tenant scope. The
   * backend requires membership for both directions (400 PIPE_TEAM_001/002).
   */
  teamId?: string | null;
  /**
   * Run-as change — presence-based: omit to leave unchanged; `null` clears it.
   * Setting it needs the authority to lend that actor's access (yourself, a
   * team you are an admin of, or anyone for a tenant admin): 403
   * PIPE_RUN_AS_DENIED otherwise.
   */
  runAs?: PipelineRunAs | null;
}

export interface PipelineFilters {
  status?: PipelineStatus;
  active?: boolean;
  /**
   * Free-text search over name (weighted) and description.
   *
   * The wire name is `q`, and it has to be: filters are serialized to the query
   * string verbatim by `buildSearchParams`, and the backend route declares `q`.
   * This was `search`, which bound to nothing — the search box refetched on every
   * keystroke and the server returned the unfiltered list, so typing appeared to
   * do nothing at all.
   */
  q?: string;
  /** Narrow the list to pipelines carrying this governance tag. */
  tag?: string;
}

// Execution Entity

export interface Execution extends BaseEntity {
  executionId: string;
  pipelineId: string;
  pipelineName: string;
  /**
   * What the run's pipeline is across re-installs: the template for an installed
   * pipeline, the pipeline id otherwise. The Executions pipeline filter lists and
   * sends these, so a default pipeline that was installed again stays one option.
   */
  pipelineLineageId?: string;
  status: ExecutionStatus;
  /** As-ran pipeline version (SFN version published at deploy time). */
  pipelineVersion?: number;
  startTime: string;
  endTime?: string;
  durationSeconds?: number;
  /** What started the run (event type / connector) — list column + filter. */
  triggerSource?: string;
  /** Pipeline environment/alias slug the run executed under (filter). */
  environmentSlug?: string;
  input?: Record<string, unknown>;
  output?: Record<string, unknown>;
  errorType?: string;
  errorMessage?: string;
  failedStateName?: string;
  /** Asset IDs this run consumed/produced — for the Assets column. */
  involvedAssets?: string[];
  /**
   * Name of the file the run worked on (the ingested object's file name). Stamped
   * when the run starts, so it is absent on runs recorded before it was kept and
   * on runs nothing file-shaped started.
   */
  subjectName?: string;
  /** Subject asset refs the run consumed. Identity only. */
  inputSubjects?: Array<{ assetId: string; representationId?: string; componentId?: string }>;
  /**
   * Catalog artifacts the run produced.
   *
   * Present on the execution detail read, and on the list when
   * `include=produced` — same field name and shape on both, so a reader never
   * has to know which surface it came from. There used to also be a `produced[]`
   * projection carrying the same fact under different key names (`repId`); it is
   * gone.
   */
  producedAssets?: ProducedAssetRef[];
  /** Ephemeral test run — excluded from operator lists by default. */
  isTest?: boolean;
  /** DRAFT# snapshot the test ran from. */
  draftId?: string;
  /** Source execution whose trigger input drove this test (by reference). */
  testInputSource?: string;
  /** SM-3 baseline: when the test started. */
  testStartedAt?: string;
  /** SM-3 baseline: first node result closed the interval. */
  firstNodeResultAt?: string;
  /** SPAWNED lineage: parent execution when this run is a sub-pipeline child. */
  parentExecutionId?: string;
  /** SPAWNED lineage: the parent pipeline that spawned this run. */
  parentPipelineId?: string;
  /** "parent" when machine-initiated by an invoke-pipeline step. */
  initiatedBy?: string;
  /** Playback: projection status category from the state document. */
  statusCategory?: string;
  /** Playback: reconciler-owned coverage verdict; absent until verified. */
  playback?: PlaybackCoverageSummary;
  /** Correlation view: the story this run belongs to (shared across a chain). */
  correlationId?: string;
  /** How the correlation id was established: explicit | event | transport | minted. */
  correlationQuality?: CorrelationQuality;
  /** The producer event that started this run, when it was event-started. */
  triggerEventId?: string;
  triggerDetailType?: string;
  /** The node run whose write started this run (a metadata write, a registration). */
  causeNodeRunId?: string;
  /** The execution whose output started this run. The ONLY basis for drawing an edge. */
  causeExecutionId?: string;
  /**
   * Three-valued, projector-derived. `resolved` when causeExecutionId is known,
   * `unresolved` when event-started but the event named no execution, `none` for
   * manual starts and rows that predate the vocabulary. Never infer an edge.
   */
  causeResolution?: CauseResolution;
  /** Hops from the chain's first event-started run; the worker refuses past 8. */
  triggerDepth?: number;
  /** Playback: the root of this run's causation tree (parent/re-drive lineage). */
  rootExecutionId?: string;
}

export type CorrelationQuality = 'explicit' | 'event' | 'transport' | 'minted';
export type CauseResolution = 'resolved' | 'unresolved' | 'none';

/**
 * Reconciler-owned Playback coverage, as surfaced on list rows.
 * The full shape lives with the playback hooks (`api/playback.ts`); the list
 * carries it verbatim so the dashboard widget and asset surfaces can render
 * coverage without a per-row state read.
 */
export interface PlaybackCoverageSummary {
  coverage?: 'complete' | 'partial' | 'pending' | string;
  verifiedAt?: string;
  verifiedThroughAt?: string;
  missingEventCount?: number;
  missingSources?: string[];
  payloadInspection?: string;
}

// Produced catalog artifacts

/**
 * What a run produced, as three genuinely different facts.
 *
 * - `asset` — a NET-NEW asset was minted.
 * - `representation` — a new variant (e.g. a proxy) was added to an existing asset.
 * - `version` — an existing variant got new bytes ("run → Proxy v4").
 *
 * These previously all rendered identically, which lost the distinction between
 * "this run created this asset" and "this run re-encoded one of its files".
 */
export type ProducedKind = 'asset' | 'representation' | 'version';

/** One essence unit of a produced representation. */
export interface ProducedComponentRef {
  componentId: string;
  /** Essence kind from the Asset Service (video / audio / image / subtitle). */
  kind?: string;
  /** Container/file format (mp4, mxf, vtt, …). */
  format?: string;
}

/**
 * One catalog artifact a run produced.
 *
 * This is the CATALOG axis of "what did this run produce" — things that exist in
 * the catalog because of this run. It is NOT the same as a step's raw outputs
 * (`StepExecution.artifacts` / `documents`, shown per-step by the step
 * inspector): a node can write three files and register two of them as
 * components of one representation, so the two counts legitimately differ and
 * the UI must label them distinctly rather than presenting either as "the
 * outputs".
 *
 * Fields are absent (not null) when the fact does not apply — a net-new asset has
 * no `representationId` at all — so a reader tests presence.
 */
export interface ProducedAssetRef {
  assetId: string;
  kind: ProducedKind;
  representationId?: string;
  /**
   * Classification AT PRODUCTION TIME, so a chip can say "Viewing Proxy" without
   * fetching the asset. Deliberately a snapshot: if the representation is later
   * reclassified, the run record still says what the run made.
   */
  purposes?: string[];
  structure?: string;
  /** The representation version this artifact is (an opaque id). */
  versionId?: string;
  sizeBytes?: number;
  components?: ProducedComponentRef[];
  /** Finer-grained lineage: the node run that produced this artifact. */
  nodeRunId?: string;
  /** SFN state name of that node run — what makes "made by <step>" linkable. */
  stepName?: string;
  /**
   * Whether the viewer may see this asset (asset-level ACL).
   *
   * DECLARED BUT NOT ENFORCED — nothing on the execution read path resolves the
   * viewer's readable asset ids yet, so treat `undefined` as "unknown", not
   * "allowed". Wiring it needs the two-lens model applied to REST, WS subscribe
   * and media-sign together; it is not a UI-only change.
   */
  permitted?: boolean;
}

// Step Execution / Timeline

/** One attempt of a node's execution (mirrors the backend StepExecution). */
/**
 * Contract error-class taxonomy (contracts error-classes).
 * Absent/`null` with `classified: false` renders "unrecognized failure".
 */
export type ErrorClass =
  | 'throttled'
  | 'transient'
  | 'permanent'
  | 'timeout'
  | 'contract'
  | 'credential'
  // The run ended at a Fail Execution step: the pipeline stopped on purpose.
  | 'stopped';

/**
 * Where a persisted document sits in a step's story — WHAT it is, not how to
 * render it. Role tokens are stable wire values and are deliberately NOT
 * camelCased by the API (`step_manifest` stays `step_manifest`), because they
 * are a shared vocabulary between the middleware that writes the document and
 * the UI that labels it.
 */
export type DocumentRole =
  'input' | 'output' | 'config' | 'error' | 'metadata' | 'step_manifest' | 'artifact';

/**
 * How a document should be rendered — mirrors the backend classifier
 * (`pipelines/domain/media_kinds.py`). `other` is an honest handoff: the type
 * is unknown, so offer a download rather than guessing at a viewer.
 */
export type MediaKind = 'image' | 'video' | 'audio' | 'text' | 'structured' | 'other';

/** A document the step persisted, as recorded on the step row itself. */
export interface StepDocumentRef {
  role: DocumentRole | string;
  uri: string;
}

/** An artifact the node reported, content-typed at write time when known. */
export interface StepArtifactRef {
  name?: string;
  role?: string;
  s3Uri: string;
  contentType?: string;
  sizeBytes?: number;
}

export interface StepExecution {
  executionId: string;
  stepName: string;
  attempt: number;
  status: NodeStatus;
  nodeInstanceId?: string;
  nodeVersion?: string;
  nodeRunId?: string;
  startTime?: string;
  endTime?: string;
  durationMs?: number;
  errorType?: string;
  errorMessage?: string;
  /** Contract error class for a failed step; null = unrecognized. */
  errorClass?: ErrorClass | null;
  /** True when errorType maps to the contract taxonomy; false = unrecognized. */
  classified?: boolean;
  /**
   * Set when the pipeline tolerated this step's failure and the run went on
   * (StepFailureHandled). The step stays failed; the run did not fail for it.
   */
  failureHandled?: {
    handling: 'failure_output' | 'join_tolerated' | string;
    error?: string;
    cause?: string;
    occurredAt?: string;
  } | null;
  /** Choice node: the branch actually taken. */
  branchTaken?: string;
  /** Map/fan-out node: iteration count. */
  itemCount?: number;
  /** Map/fan-out node: how many chunks the prepare step actually produced. */
  chunkCount?: number;
  /** Map/fan-out node: Step Functions map-run identity. */
  mapRunId?: string;
  /** Map/fan-out node: immutable map-run manifest reference. */
  mapManifestUri?: string;
  stepManifestUri?: string;
  reused?: boolean;
  /** "reused from" provenance: the producing execution id. */
  reusedFromExecutionId?: string;
  /** The producing run's step manifest reference. */
  reusedFromStepManifestUri?: string;
  /** Sub-pipeline step: the spawned child execution id (drill-through). */
  childExecutionId?: string;
  /** Sub-pipeline step: the child pipeline id. */
  childPipelineId?: string;

  // Self-describing observability. The step row now carries WHERE its own
  // evidence lives, rather than the reader reverse-engineering a log group from
  // the pipeline resource manifest (which only ever mapped Lambda-backed nodes).
  /** CloudWatch log group of the compute that ran this step. */
  logGroup?: string;
  /** The exact log stream — narrows a tail from the whole group to one invocation. */
  logStream?: string;
  /** Lambda request id, for correlating against a raw CloudWatch search. */
  lambdaRequestId?: string;
  /**
   * In-state Step Functions retry count. Distinct from `attempt`, which is the
   * redrive epoch: a step can retry several times within a single attempt.
   */
  retryCount?: number;
  /**
   * Documents this step persisted, keyed by role. Emitted as a LIST (not a map)
   * so the role tokens survive the API's recursive key camelCasing intact.
   */
  documents?: StepDocumentRef[];
  /** Artifacts the node itself reported, with content type when it knew one. */
  artifacts?: StepArtifactRef[];
  /**
   * Pipeline-state documents this step wrote (`NodeRunCompleted.state_writes`, at
   * most 20). Never values: scope, name, group,
   * revision, size and whether it overflowed to S3.
   */
  stateWrites?: StepStateWriteRef[];
  /** More than 20 writes: the list above is the first 20. */
  stateWritesTruncated?: boolean;
}

/** One pipeline-state write of a step. */
export interface StepStateWriteRef {
  scope: 'pipeline' | 'step' | 'execution';
  name: string;
  group?: string;
  revision: number;
  sizeBytes?: number;
  overflow?: boolean;
}

/** A timeline entry — one node, latest attempt + attempt history. */
export interface TimelineEntry extends StepExecution {
  attemptCount: number;
  attempts: StepExecution[];
  /**
   * Wave structure (synthetic Parallel containers the ASL compiler emits for
   * independent nodes at the same topological level — not authored steps).
   * Members carry `parentWave`; the container row itself carries `isWave` +
   * `waveMembers` so the UI can nest members inside their wave.
   */
  parentWave?: string;
  isWave?: boolean;
  waveMembers?: string[];
}

// DLQ Message

export interface DLQMessage {
  dlqMessageId: string;
  messageId: string;
  pipelineId: string;
  tenantId: string;
  originalPayload: Record<string, unknown>;
  errorHistory: Array<{
    timestamp: string;
    errorType: string;
    errorMessage: string;
  }>;
  retryCount: number;
  status: 'pending' | 'resubmitted' | 'discarded';
  discardReason?: string;
  createdAt: string;
  updatedAt: string;
}

// Note: the Pipelines API returns the pipeline `configuration` blob verbatim in
// the camelCase shape produced by the workflow-canvas serializer (see
// `serializePipeline`/`deserializePipeline`). There is no separate snake_case
// wire representation on this path, so no wire-format types are defined here.
