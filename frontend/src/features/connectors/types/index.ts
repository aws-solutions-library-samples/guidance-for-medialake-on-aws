/**
 * Connector Types
 * TypeScript interfaces for the Connector Service
 *
 * A connector type DECLARES its settings in the platform's parameter language — the
 * same one node manifests use — and the closed list of things its worker answers.
 * Nothing here knows a connector type: a connector's
 * settings are its `config`, read through the declaration.
 */

import type { HealthBand } from '@/shared/types/health';
import type { BaseEntity } from '@/shared/api/types';
import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';

// Core Types

/** A connector type is catalog content (`s3`, …), not a closed list in code. */
export type ConnectorType = string;
export type ConnectorStatus =
  | 'active'
  | 'inactive'
  | 'error'
  | 'syncing'
  | 'provisioning'
  // Created, and waiting for the customer to deploy their side and press Check connection.
  | 'awaiting_setup';

/** The bucket Media Lake made for a connector that copies into one (`landingBucket`). */
export interface ConnectorLandingBucket {
  name: string;
  region?: string;
}

/** Where a connector's files come from (`sourceStorage`): a provider and what names the place. */
export interface ConnectorSourceStorage {
  provider: string;
  bucket?: string;
  account?: string;
}

/** How a sync runs: `count` lists and reports totals, `copy` copies what the catalog lacks. */
export type SyncMode = 'count' | 'copy';

/** `ConnectorSummary.provisioning`: where the asynchronous creation of a connector stands. */
export type ProvisioningState = 'running' | 'succeeded' | 'failed';

export interface ConnectorProvisioning {
  state: ProvisioningState;
  /** 1-based: the step in progress while running, the last step reached otherwise. */
  step: number;
  totalSteps: number;
  /** Stable id of the step; the web app maps it to a label. */
  stepKey?: string;
  /** Every step key of the run, in order (`stepKeys[step - 1] === stepKey`). */
  stepKeys?: string[];
  startedAt?: string;
  updatedAt?: string;
  /** Only when `failed`. */
  error?: { code: string; message: string };
}
export type IntegrationMethod = 'eventbridge' | 'polling' | 'webhook';
export type DlqSource = 'SQS_DLQ' | 'LAMBDA_DLQ' | 'HUMAN_REVIEW' | 'WORKER_DIRECT';
export type Retryability = 'retryable' | 'terminal';
export type FailureOrigin = 'realtime' | 'sync';
export type Severity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
// 'source': one watched source of a connector whose worker runs its own sync.
export type SyncType = 'incremental' | 'full' | 'manual' | 'source';
export type SyncStatus =
  'pending' | 'discovering' | 'processing' | 'running' | 'completed' | 'failed' | 'cancelled';
export type DeleteMode = 'keep_assets' | 'orphan_assets' | 'archive_assets';

/**
 * What a connector's worker can be asked to do (closed; `CAPABILITIES` in the declaration).
 * The UI offers an action by the capability that answers it, never by connector type.
 */
export type Capability =
  | 'browse'
  | 'notify'
  | 'poll'
  | 'sync'
  | 'sources'
  | 'read_range'
  | 'upload'
  // Creates new sources in the remote system for the derived assets it mints.
  | 'create_derived_asset_sources'
  // Publishes the connector's own events on the platform bus (TAMS's own events).
  | 'publish_events'
  // The remote system's sources can be previewed before a connector exists.
  | 'source_preview'
  // The worker sweeps its own state when the connector is deleted; until it has, the
  // delete answers 409 `CLEANUP_IN_PROGRESS` and is sent again.
  | 'cleanup'
  // The worker answers a read-only `stats` summary for the connector's own page.
  | 'stats';

/**
 * Who owns the remote system: `managed` when Media Lake does (the intake bucket) — such
 * a connector cannot be deleted. A platform field, not a setting.
 */
export type ConnectorOwnership = 'customer' | 'managed';

/**
 * A connector's settings: the declared parameters' values, stored and served verbatim
 * under the declared names (`config.bucketName`, `config.prefixFilter.include`).
 */
export type ConnectorSettings = Record<string, unknown>;

/**
 * What one connector type version declares about its settings and its worker.
 *
 * `parameters` use the node settings form's descriptor shape (camelCase keys), so the
 * form renders them as it renders a node's. `configSchema` is the JSON Schema the
 * service validates against (unknown keys refused at every depth) and `defaults` what
 * it fills into an empty `config`.
 */
export interface ConnectorDeclaration {
  /** Whether the version is on the declared model at all; an undeclared one cannot be created. */
  declared: boolean;
  parameters: NodeFieldDescriptor[];
  /** What each selected source carries; empty for every type today. */
  sourceParameters: NodeFieldDescriptor[];
  capabilities: Capability[];
  /** Top-level settings fixed when the connector is created (its identity). */
  immutableParameters: string[];
  configSchema: Record<string, unknown> | null;
  sourceConfigSchema: Record<string, unknown> | null;
  /** The declared defaults applied to `{}` — what the server fills in, groups included. */
  defaults: Record<string, unknown>;
  /** The declared source defaults applied to `{}`. */
  sourceDefaults: Record<string, unknown>;
  /** Set by a type whose files are copied into a bucket Media Lake makes for it. */
  landingBucket?: { ingest: { connector: string; version: string } } | null;
  /**
   * Set by a type that names where its files come from: the provider, and the NAMES of the
   * settings that hold the bucket and the account (the connector's own `sourceStorage` has
   * their values).
   */
  sourceStorage?: { provider: string; bucket?: string; account?: string } | null;
  /**
   * Set by a type the customer must deploy something for. The connector then ends creation
   * in `awaiting_setup`, and its page offers the setup steps.
   */
  setup?: ConnectorSetupDeclaration | null;
}

/** A type's `setup` block as the declaration serves it (`values` name where each comes from). */
export interface ConnectorSetupDeclaration {
  kind: 'git' | 'file';
  path: string;
  values: Array<{ name: string; from: string }>;
  secrets: Array<{ name: string; from: string }>;
  outputs: string[];
  pack?: string;
}

/**
 * How many source versions of each asset the connector keeps.
 * `inherit` takes the deploy default; `match_s3` follows the bucket, and then
 * `maxVersions` is the count kept when the bucket expires versions by days only.
 */
export interface VersionRetention {
  mode: 'inherit' | 'fixed' | 'match_s3';
  maxVersions?: number | null;
}

/** Where the retention in force came from. */
export type VersionRetentionSource =
  | 'deploy_default'
  | 'connector'
  | 's3_lifecycle'
  | 's3_unversioned'
  | 's3_days_fallback'
  | 's3_unreadable_fallback';

/** The retention in force (read-only), computed by the Connectors API. */
/** A connector's storage-tiering settings, with the platform defaults filled in. */
export interface ConnectorTiering {
  /** Media Lake-managed lifecycle rules on the bucket (needed for colder moves). */
  enabled: boolean;
  classes: { online: string; nearline: string; offline: string };
  available: boolean;
  unavailableReason?: string | null;
}

export interface EffectiveVersionRetention {
  mode: string;
  maxVersions: number;
  source: VersionRetentionSource | string;
  inherited?: boolean;
  s3?: {
    versioning?: string;
    ruleId?: string;
    newerNoncurrentVersions?: number;
    noncurrentDays?: number;
  } | null;
  error?: string | null;
  evaluatedAt?: string | null;
}

/**
 * One connector type this deployment can create (`GET /connectors/catalog`), read from
 * the type's newest available catalog version.
 */
export interface ConnectorTypeEntry extends ConnectorDeclaration {
  connectorType: string;
  version: string;
  /** The package name (`template.name`). */
  name: string;
  /** What the wizard shows for the type; the catalog is the only source of a type's label. */
  displayName: string;
  description: string;
  releaseDate: string;
}

export interface HealthCheck {
  band: HealthBand;
  latencyMs?: number;
  lastCheck: string;
}

/**
 * Last-sampled queue/DLQ depth gauges (stamped by the backend sampler).
 * Served on list/detail for initial paint, then kept fresh via the
 * `connector.queue_stats` realtime subscription.
 */
export interface QueueStats {
  queueDepth: number;
  sqsDlqDepth: number;
  lambdaDlqDepth: number;
  humanReviewPending: number;
  sampledAt?: string;
}

// Connector Entity

/** A connector as the list serves it (`GET /connectors`). */
export interface ConnectorSummary extends BaseEntity {
  connectorId: string;
  name: string;
  /** Served on the detail only (`GET /connectors` leaves it out). */
  description?: string;
  connectorType: ConnectorType;
  status: ConnectorStatus;
  statusMessage?: string;
  /** The declared settings, verbatim. */
  config: ConnectorSettings;
  /** The capabilities of the version it runs (`[]` when that version declares none). */
  capabilities: Capability[];
  ownership: ConnectorOwnership;
  /** The per-connector Worker execution role the provisioner created — the
   * identity the connector actually runs as. A cross-account access role, when a
   * type has one, is one of its settings. */
  connectorRoleArn?: string;
  /** Platform-owned version policy beside the declared settings (S3 only). */
  versionRetention?: VersionRetention;
  effectiveVersionRetention?: EffectiveVersionRetention;
  /** Whether a sync records each new object's older S3 versions as history. */
  importHistory?: boolean;
  /** Storage tiering opt-in, tier → class mapping, availability. */
  tiering?: ConnectorTiering;
  objectCount: number;
  totalSize: number;
  deployedVersion?: string;
  /** Active sync job id ("NONE" when idle). */
  activeSyncJobId?: string;
  /** Region where the connector resources are deployed (satellite region) */
  deploymentRegion?: string;
  /** Account ID where the connector resources are deployed */
  deploymentAccountId?: string;
  /** Satellite ID this connector is associated with */
  satelliteId?: string;
  /** Whether this connector operates in satellite mode */
  satelliteMode?: boolean;
  /** Number of events buffered on the ingestion queue (null if unreadable) */
  bufferedEventCount?: number | null;
  /** Last-sampled queue/DLQ gauges (absent until the first sample lands). */
  queueStats?: QueueStats;
  /**
   * Whether the connector was provisioned with an ingestion queue. Queue, DLQ and Human
   * Review numbers exist only when it was; a polling connector has none to show.
   */
  hasQueue?: boolean;
  /**
   * Set while an integration the settings name needs a new sign-in
   * (`state: 'lost'`); the connector cannot authenticate until it is reconnected.
   */
  authorization?: ConnectorAuthorization | null;
  /** Progress of the asynchronous creation (`status: 'provisioning'`, or a failed one). */
  provisioning?: ConnectorProvisioning | null;
  /** The bucket Media Lake made for the connector; absent until made, and for a type without one. */
  landingBucket?: ConnectorLandingBucket | null;
  /** Where the files come from; absent for a type that declares none. */
  sourceStorage?: ConnectorSourceStorage | null;
  /** When the first `copy` sync started. A `count` never sets it. */
  firstCopyStartedAt?: string | null;
}

/** `ConnectorSummary.authorization`: the integration whose sign-in was lost. */
export interface ConnectorAuthorization {
  state: 'lost' | string;
  integrationId?: string;
  /** When the sign-in was lost (ISO-8601). */
  at?: string;
}

/** A connector as the detail serves it (`GET /connectors/{id}`, and POST / PATCH). */
export interface ConnectorDetail extends ConnectorSummary {
  versionDeployedAt?: string;
  healthCheck?: HealthCheck;
  createdBy: string;
  /** The declaration of the version it runs (the type's newest until it runs one). */
  declaration: ConnectorDeclaration;
  /** Whether the worker has recorded an Asset Service circuit-breaker state. */
  hasBreaker?: boolean;
  /** A webhook-mode connector's store webhook; absent when it never asked for one. */
  webhook?: ConnectorWebhook | null;
}

/** Where a connector's store webhook is: the connector read's `webhook.state`. */
export type ConnectorWebhookState =
  'activating' | 'activation_failed' | 'active' | 'repairing' | 'degraded' | 'deactivating';

/** A connector's store webhook as the connector read serves it. */
export interface ConnectorWebhook {
  state: ConnectorWebhookState;
  /** Why activation failed (`reason`) or why the last check could not repair it (`code`). */
  lastError?: { code?: string; reason?: string; message?: string };
  requestedAt?: string;
  endpointUrl?: string;
  lastDeliveryAt?: string;
  checkedAt?: string;
  repairedAt?: string;
  keyCreatedAt?: string;
  /** The connector is paused, so its store webhook is disabled on purpose. */
  paused?: boolean;
  /** A key rotation has started and the store has not switched to the new key yet. */
  rotationInProgress?: boolean;
}

/**
 * What the connector caches hold: a list row, or the detail once it has been read —
 * so the detail-only fields are optional here.
 */
export type Connector = ConnectorSummary &
  Partial<
    Pick<
      ConnectorDetail,
      'versionDeployedAt' | 'healthCheck' | 'createdBy' | 'declaration' | 'hasBreaker' | 'webhook'
    >
  >;

// CRUD Request/Response

/** `POST /connectors`: the type's settings travel as `config`, validated by its declaration. */
export interface CreateConnectorInput {
  name: string;
  description?: string;
  connectorType: ConnectorType;
  config: ConnectorSettings;
  versionRetention?: VersionRetention;
  importHistory?: boolean;
  /**
   * Client-only: sent as the `Idempotency-Key` header, never in the body. One per
   * wizard open, so a re-send of the same create is answered with the first answer.
   */
  idempotencyKey?: string;
}

/**
 * `PATCH /connectors/{id}`. `config` is a JSON merge patch (RFC 7386) over the stored
 * settings: a key set to `null` clears it back to its default, objects merge. An
 * immutable setting cannot change (400 `IMMUTABLE_SETTING`).
 */
export interface UpdateConnectorInput {
  name?: string;
  description?: string;
  status?: 'active' | 'inactive';
  config?: Record<string, unknown>;
  versionRetention?: VersionRetention;
  importHistory?: boolean;
  tiering?: { enabled?: boolean; classes?: Partial<ConnectorTiering['classes']> };
}

// Available Buckets

export interface AvailableBucket {
  name: string;
  /** `null` when the bucket's region could not be read. */
  region: string | null;
  accountId: string;
  source: 'primary' | 'same-account' | 'cross-account';
  satelliteDisplayName?: string;
  createdAt: string;
  alreadyConnected: boolean;
}

export interface DeleteConnectorInput {
  confirm: boolean;
  mode?: DeleteMode;
  acknowledgeDlqMessages?: boolean;
  forceDeleteLastConnector?: boolean;
}

export interface ConnectorFilters {
  status?: ConnectorStatus;
  type?: string;
}

// Connectivity Test

export interface ConnectivityTestResult {
  canAssumeRole?: boolean;
  canListBucket: boolean;
  canReadObjects: boolean;
  eventBridgeConfigured: boolean;
  /** Derived hard-gate verdict — activation is refused unless this passes. */
  passed: boolean;
  errors: Array<{ step: string; error: string; hint?: string }>;
}

// Sync

export interface SyncHistoryEntry {
  syncId: string;
  type: SyncType;
  status: SyncStatus;
  startedAt: string;
  completedAt?: string;
  stats: Record<string, number>;
  /** Stable actor id (Cognito sub) — always present. */
  triggeredBy: string;
  /** Human-readable actor identity, denormalized at trigger time.
   * Absent on rows written before the field existed and on system syncs. */
  triggeredByEmail?: string;
  /** `count` or `copy`; absent on rows written before sync modes. */
  mode?: SyncMode;
}

// Setup (`GET /connectors/{id}/setup`, `POST /connectors/{id}/setup/check`)

/** Where a `git` template is read from. */
export interface SetupTemplateRepo {
  repo: string;
  path: string;
  ref: string;
}

/** A `file` template: the view only says a download exists. */
export interface SetupTemplateDownload {
  download: boolean;
}

/** The body of `GET /connectors/{id}/setup`, built from the type's `setup` declaration. */
export interface ConnectorSetupView {
  provider: string | null;
  kind: 'git' | 'file';
  template: Partial<SetupTemplateRepo> & Partial<SetupTemplateDownload>;
  values: Array<{ name: string; value: string }>;
  /** The values as one base64 JSON value, when the type declares a pack. */
  pack?: { name: string; value: string };
  /** Secret names only. A secret is shown once, when it is made, and never read back. */
  secrets: string[];
  /** Settings the person types back after the deploy. */
  outputs: Array<{ name: string; set: boolean }>;
}

/**
 * A new setup key made by `POST /connectors/{id}/setup/secret`. Shown once: it is held in
 * the setup panel's own state only, never in a cache, a store, storage or a log.
 */
export interface SetupSecretMade {
  /** The secret's name, as the setup view's `secrets` gives it. */
  name: string;
  /** The new key. */
  value: string;
  /** ISO 8601 UTC: until when the key made before this one keeps working. */
  previousValidUntil: string | null;
}

export type SetupCheckStatus = 'pass' | 'warn' | 'fail';

export interface SetupCheckRow {
  name: string;
  status: SetupCheckStatus;
  code?: string;
  message?: string;
}

/** The body of `POST /connectors/{id}/setup/check`. */
export interface SetupCheckResult {
  passed: boolean;
  checks: SetupCheckRow[];
  /** The connector's status after the check (`active` on a pass from `awaiting_setup`). */
  status: string;
}

// DLQ

export interface DlqSummary {
  sqsDlqDepth: number;
  lambdaDlqDepth: number;
  humanReviewPending: number;
  last24hFailed: number;
  /** Canonical band. Replaces a `green | yellow | red` triple with no `unknown`. */
  band: HealthBand;
}

// Version Management

export interface CurrentVersion {
  version: string;
  deployedAt: string;
  major: number;
}

export interface AvailableVersion {
  version: string;
  releaseDate: string;
  major: number;
  breaking: boolean;
}

export interface VersionStatus {
  current: CurrentVersion;
  available: AvailableVersion;
  canUpgrade: boolean;
  breakingChange: boolean;
  /** Retained rollback history (most-recent first). */
  previousVersions?: PreviousVersion[];
}

export interface PreviousVersion {
  version: string;
  deployedAt: string;
  deployedBy: string;
}

export interface UpgradeRequest {
  targetVersion?: string;
}

export interface UpgradeResponse {
  connectorId: string;
  previousVersion: string;
  newVersion: string;
  upgradeInitiatedAt: string;
}

export interface RollbackResponse {
  connectorId: string;
  previousVersion: string;
  newVersion: string;
  rollbackInitiatedAt: string;
}

// Metrics (CloudWatch time-series)

export type ConnectorMetricKey =
  | 'queueBacklog'
  | 'messagesSent'
  | 'messagesReceived'
  | 'oldestMessageAge'
  | 'dlqDepth'
  | 'invocations'
  | 'errors'
  // The live-source series, served to a connector that declares `sources`.
  | 'observations'
  | 'observationsFailed'
  | 'observeDurationP95'
  | 'headLag'
  | 'storeErrors'
  | 'rangeReads'
  | 'rangeReadsFailed'
  | 'rangeReadDurationP95'
  | 'derivedAssets'
  | 'windowsAnnounced'
  | 'tickFanoutFailures'
  // Served to a connector that also declares `create_derived_asset_sources`.
  | 'cutsWritten'
  | 'cutSegments'
  | 'cutWriteFailures'
  | 'cutsDeleted'
  | 'cutGapSeconds';

export type MetricWindow = '1h' | '6h' | '24h' | '7d' | '30d';

export interface MetricDatapoint {
  /** ISO-8601 timestamp */
  t: string;
  /** Metric value at that timestamp */
  v: number;
}

export interface MetricSeries {
  metric: ConnectorMetricKey | string;
  label: string;
  unit: string;
  /** Whether the connector's Overview chart plots it (the backend decides, by what exists). */
  overview?: boolean;
  datapoints: MetricDatapoint[];
}

export interface ConnectorMetrics {
  connectorId: string;
  window: MetricWindow;
  period: number;
  startTime: string;
  endTime: string;
  series: MetricSeries[];
}

export interface ConnectorMetricBreakdown {
  connectorId: string;
  connectorName: string;
  series: MetricSeries[];
}

export interface AggregateConnectorMetrics {
  window: MetricWindow;
  period: number;
  startTime: string;
  endTime: string;
  series: MetricSeries[];
  connectors: ConnectorMetricBreakdown[];
}

// Debug Console

// -- Single-object ingestion trace -------------------------------

export type TraceOutcome =
  'registered' | 'no_op' | 'failed' | 'pending' | 'not_an_asset_by_design' | 'duplicate_review';

export type TraceStepStatus = 'ok' | 'failed' | 'skipped' | 'pending';

export interface TraceStep {
  stage: string;
  status: TraceStepStatus | string;
  detail?: string | null;
  errorCode?: string | null;
  retryability?: string | null;
  isAnchor: boolean;
}

export interface ObjectTrace {
  connectorId: string;
  storageUri: string;
  outcome: TraceOutcome | string;
  anchorStage?: string | null;
  noSecrets: boolean;
  steps: TraceStep[];
}

export type InvocationOutcome = 'ingested' | 'skipped' | 'failed' | 'pending';

export interface InvocationEntry {
  timestamp: string;
  objectKey: string;
  origin: FailureOrigin | string;
  outcome: InvocationOutcome | string;
  errorCode?: string | null;
  errorClass?: string | null;
  retryability?: string | null;
  durationMs?: number | null;
}

export interface InvocationStream {
  connectorId: string;
  window: string;
  count: number;
  invocations: InvocationEntry[];
}

export interface InvocationFilters {
  window?: '1h' | '6h' | '24h' | '7d';
  outcome?: string;
  /** The worker's own origin value (`realtime`/`sync` for an object store, `tick`/`api` …). */
  origin?: string;
  errorClass?: string;
  q?: string;
  limit?: number;
}

export type BreakerStateValue = 'closed' | 'half_open' | 'open';

export interface BreakerState {
  state: BreakerStateValue | string;
  waiting: number;
  replayAllowed: boolean;
  label: string;
}

// S3 Explorer

export interface ExplorerObjectRow {
  key: string;
  name: string;
  size: number;
  storageClass: string;
  lastModified: string;
  etag: string;
}

export interface ExplorerFolder {
  prefix: string;
  name: string;
}

export interface ExplorerListing {
  prefix: string;
  folders: ExplorerFolder[];
  objects: ExplorerObjectRow[];
  nextToken: string | null;
  hasMore: boolean;
}

export type RegistrationStatusValue =
  | 'registered'
  | 'no_op'
  | 'duplicate_review'
  | 'prefix_excluded'
  | 'outside_root'
  | 'failed'
  | 'pending';

export interface RegistrationStatus {
  storageUri: string;
  status: RegistrationStatusValue | string;
  decision?: string;
  assetId?: string | null;
  errorCode?: string | null;
  reason?: string;
}

export interface ExplorerBrowseParams {
  prefix?: string;
  token?: string;
  search?: string;
  mode?: 'objects' | 'folders';
}

/**
 * Add or remove a pattern on the connector's key filter. A key is ingested when
 * it matches an `include` pattern (or `include` is empty) and no `exclude` pattern; a
 * pattern without `*`, `?` or `[` is a key prefix.
 */
export interface ManagePrefixInput {
  connectorId: string;
  action: 'add' | 'remove';
  prefix: string;
  list?: 'include' | 'exclude';
}

/** The key filter as the explorer's prefix route returns it. */
export interface PrefixFilterLists {
  include: string[];
  exclude: string[];
}

export interface CreateFolderInput {
  connectorId: string;
  prefix: string;
}

// Sources (connectors whose version declares `sources`)

/**
 * Where a source's media stands, derived by the assets service on read: `complete` once
 * an end is recorded, `stalled` when the head has stopped advancing, otherwise `live`.
 */
export type SourceLiveness = 'live' | 'stalled' | 'complete';

/** The last observation's failure, as the worker recorded it on the source's state. */
export interface ConnectorSourceError {
  code: string;
  message: string;
}

/**
 * One watched source (`GET /connectors/{id}/sources` item): the `SOURCE#` row the API
 * wrote, joined with the `SOURCESTATE#` row the worker writes. Every state field is
 * absent until the source has been observed once.
 */
export interface ConnectorSource {
  /** Opaque to the platform: URL-safe, lower case, at most 128 characters. */
  sourceRef: string;
  label?: string | null;
  status?: string;
  addedAt?: string | null;
  addedBy?: string | null;
  /** The asset the source became, once registered. */
  assetId?: string | null;
  liveness?: SourceLiveness | null;
  /** How far the source has grown: Unix-epoch nanoseconds as a decimal string. */
  head?: string | null;
  /** When the worker last observed the source (ISO-8601). */
  observedAt?: string | null;
  error?: ConnectorSourceError | null;
  /**
   * How far the head is behind wall time (seconds), read in the source's media clock.
   * Only for an open source whose worker records its clock.
   */
  headLagSeconds?: number | null;
  /**
   * How long ago the store last changed the source's segments (seconds), by the store's
   * own clock. Shown beside the lag: a media clock read wrongly shows as a gap between the two.
   */
  storeAgeSeconds?: number | null;
  /** When an observation last succeeded (ISO-8601). */
  succeededAt?: string | null;
  /** Observations failed in a row; 0 after a success. */
  failureCount?: number | null;
  /**
   * The earliest instant the store still holds media for (Unix-epoch ns as a decimal
   * string); it only moves later. Only from a connector that reports it (TAMS).
   */
  availableFrom?: string | null;
  /**
   * With "Create TAMS sources for derived assets" on: the head when it was turned on
   * (only derived ranges starting from here get sources of their own), Unix-epoch ns as
   * a string.
   */
  writeSince?: string | null;
  /** The rendition the source plays (its external id), as the last snapshot chose it. */
  playingExternalId?: string | null;
  /** The flows the source's head is read from (video first, at most two). */
  playingFlowIds?: string[] | null;
  /**
   * The source's settings: what the connector type's `sourceParameters` declare, with
   * their defaults filled in by the first watch. How the source is divided into assets
   * and how much new media is announced for analysis at a time.
   */
  config?: ConnectorSettings | null;
}

/**
 * A source this Media Lake deployment created for one of its derived assets: it is
 * already in Media Lake, as a cut of `originLabel`, and cannot be watched.
 */
export interface CreatedByMediaLake {
  /** The derived asset, when it is in this tenant. */
  assetId?: string | null;
  originLabel?: string | null;
  originSourceRef?: string | null;
  /** TAMS timestamps (`seconds:nanoseconds`) of the cut's range. */
  cutStart?: string | null;
  cutEnd?: string | null;
}

/** A source the connector could watch (`GET /connectors/{id}/sources/available` item). */
export interface AvailableSource {
  sourceRef: string;
  label: string;
  description?: string | null;
  live?: boolean | null;
  /**
   * The parent this entry sits in, when the worker lists a tree (a folder store). Its
   * presence is what makes the add-source dialog a tree instead of a flat list.
   */
  parent?: string | null;
  /**
   * Set on the store's root itself (Box's "All Files"): watching it copies the whole
   * account. It has no `parent`, is never opened (its children are the other top-level
   * entries) and is shown with its own translated label.
   */
  root?: boolean | null;
  /** Set when this deployment created the source for a derived asset. */
  createdByMediaLake?: CreatedByMediaLake | null;
}

/** One page of available sources. */
export interface AvailableSourcesPage {
  items: AvailableSource[];
  nextCursor?: string | null;
}

/**
 * `PUT /connectors/{id}/sources/{sourceRef}`: watch a source, or change a watched one's
 * settings. Idempotent. A body without `config` keeps the stored settings (the declared
 * defaults the first time); one with `config` replaces them, validated against the type's
 * `sourceConfigSchema`.
 */
export interface WatchSourceInput {
  connectorId: string;
  sourceRef: string;
  label?: string;
  config?: ConnectorSettings;
}

/** `DELETE /connectors/{id}/sources/{sourceRef}`. */
export interface UnwatchSourceInput {
  connectorId: string;
  sourceRef: string;
}

// Sync live view (Sync History): one sync, stage by stage.

export interface SyncQueueState {
  visible?: number;
  inFlight?: number;
  delayed?: number;
  oldestAgeSeconds?: number;
  backlog?: number | null;
}

export interface SyncConsumerSettings {
  maxConcurrency: number;
  batchSize: number;
  batchingWindowSeconds: number;
  reservedConcurrency: number | null;
  lookupConcurrency: number;
  enabled?: boolean;
}

export type SyncPipelineStage =
  | {
      id: 'batch';
      batchJobId?: string;
      status?: string;
      tasksSucceeded?: number;
      tasksFailed?: number;
      totalTasks?: number;
    }
  | {
      id: 'intake';
      functionName?: string;
      exists?: boolean;
      reservedConcurrency?: number | null;
      keptUntil?: string;
    }
  | ({ id: 'workQueue'; deadLetter?: number } & SyncQueueState)
  | ({ id: 'consumer' } & Partial<SyncConsumerSettings>)
  | ({ id: 'ingestion' } & SyncQueueState);

export interface SyncPipelineView {
  jobId: string;
  connectorId: string;
  status: string;
  statusMessage?: string;
  manifestMode?: string;
  live: boolean;
  startedAt?: string;
  elapsedSeconds?: number | null;
  progress: { total: number; processed: number; errors: number; remaining: number };
  stages: SyncPipelineStage[];
  drain: {
    etaSeconds: number | null;
    ratePerSecond: number | null;
    oldestMessageAgeSeconds: number;
    retentionSeconds: number;
    retentionLeftSeconds: number;
    requiredRatePerSecond: number | null;
    withinRetention: boolean | null;
  };
  updatedAt?: string;
}

export interface SyncLogLine {
  timestamp: number;
  source: 'intake' | 'consumer' | 'engine' | 'completion';
  message: string;
}

export interface SyncFailure {
  key: string;
  reason: string;
  status: 'failed' | 'retrying';
  attempts: number;
  failedAt: string;
}

export interface SyncFailureRun {
  runId: string;
  status: 'running' | 'completed' | 'failed';
  queued: number;
  scanned: number;
  reason?: string | null;
  prefix?: string | null;
  startedAt?: string;
  finishedAt?: string | null;
  error?: string | null;
}

export interface SyncFailureSummary {
  total: number;
  byStatus: Record<string, number>;
  byReason: Array<{ reason: string; count: number; failed: number }>;
  byPrefix: Array<{ prefix: string; count: number; failed: number }>;
  complete: boolean;
  run: SyncFailureRun | null;
}
