/**
 * Templates catalog types — mirrors the backend listing contract.
 *
 * The facet axis names are the closed set from `domain/facets.py`. They are
 * strings on the wire in *both* directions and must stay byte-identical: the
 * query parameter, the projection field, the i18n key and this union are the four
 * places AR20 names, and a rename in any one of them makes facet counts
 * disagree with the rows they count.
 */

/** The closed facet axis set. `origin` is reserved and not selectable yet. */
export const FACET_AXES = [
  'content_type',
  'kind',
  'category',
  'tags',
  'required_integration',
] as const;

export type FacetAxis = (typeof FACET_AXES)[number];

/** What a catalog entry is. `domain` is deliberately not an axis name (AR20). */
export type CatalogDocType = 'package' | 'resource' | 'internal_template';

export type CatalogSort =
  | 'name'
  | 'recent'
  | 'category'
  | 'content_type'
  /**
   * The listing's DEFAULT order: packages before resources, alphabetical within
   * each. Deliberately not a column — no single header expresses a two-key sort, so
   * the grid holds no sort state under it and shows no sort indicator. Sorting by
   * `name` alone interleaved the handful of importable packages among seventy-odd
   * individual resources.
   */
  | 'content_type_name'
  | 'kind'
  | 'tags'
  | 'version';

/** Explicit direction; omitted means the axis's natural one (`recent` is desc). */
export type CatalogSortOrder = 'asc' | 'desc';

export interface CatalogEntry {
  /** Present on every doc type. */
  docType: CatalogDocType;
  name: string;
  description: string;
  category: string;
  tags: string[];
  /** Always a list, whatever the doc type — one field backs the `kind` axis. */
  kind: string[];
  origin: string;
  tenantId: string;
  /** Identity, one of which is set depending on `docType`. */
  packageId?: string;
  standaloneResourceId?: string;
  templateId?: string;
  latestReleaseVersion?: string | null;
  currentVersion?: string | null;
  /**
   * When the latest release was published (ISO 8601). Backs the Published
   * column and the server's `recent` sort. Absent on entries whose roots
   * predate the field — those render the em-dash and sort to the end.
   */
  releasedAt?: string | null;
  /** Governance state — present on external entries. */
  publicationState?: string;
  availabilityState?: string;
  /** Integrations the entry requires. Rendered as chips, never recomputed. */
  requiredIntegrations?: string[];
  /**
   * Variables an import MUST be given a value for. Server-derived: a declaration
   * with no default is required whether or not it says so, so this is never
   * recomputed from `variables` here.
   *
   * Non-empty means the import will park until they are supplied — which is the one
   * thing a listing could not say before, while it could already warn about a missing
   * credential via `requiredIntegrations`.
   */
  requiredVariables?: string[];
  /**
   * How many standalone resources a package release pulls in, keyed by kind.
   *
   * Package plane only — a resource IS one resource and carries no counts.
   *
   * This has always been on the wire and was simply never declared: the projector
   * writes `resource_counts` onto the browse doc (`infra/browse_docs.py`),
   * `search_catalog` returns each hit's `_source` whole with no field selection,
   * and `paginated_response` camelCases it on the way out. So reading it needs no
   * backend change and no reindex — but it is still optional here, because the
   * degraded listing projects base-table records through a different path, and a
   * package root written before the field existed has none.
   */
  resourceCounts?: Record<string, number>;
  /** The kinds present in `resourceCounts`, server-sorted. Same provenance. */
  resourceKinds?: string[];
  /**
   * Whether this tenant currently runs anything from this entry. Server-provided
   * derived from **liveness** rather than from import history — so an
   * entry whose imported resources were all deleted reads `false`.
   *
   * `undefined` means "not answered", which is a real case: the degraded listing
   * issues no imports read at all. Distinct from `false`, which means asked-and-no.
   */
  imported?: boolean;
  /** Present only when the tenant has an import record for this entry. */
  importedEntry?: ImportedEntrySummary;
}

/** One of the tenant's integrations, offered for a requirement. */
export interface IntegrationCandidateSummary {
  integrationId: string;
  authMethod: string;
  provider: string;
  name: string;
  grantedScopes: string[];
  status: string;
}

/**
 * One binding decision, as the server resolved it.
 *
 * Every derived flag is **server-computed**: `resolved`, `needsDecision` and
 * `satisfiesActivation` encode the server's matching rules, and a client that recomputed any
 * of them would be a second implementation of the thing that decides whether the job
 * parks.
 */
export interface BindingRequirement {
  /** The node that needs it. Always present — a requirement without its node is not
   * actionable when several nodes want the same integration. */
  logicalNodeRef: string;
  nodeType: string;
  ref: string;
  provider: string;
  authType: string;
  required: boolean;
  requiredScopes: string[];
  integrationId?: string | null;
  source: 'supplied' | 'auto_matched' | 'unresolved';
  candidates?: IntegrationCandidateSummary[];
  /** Required scopes the chosen integration does not grant. A warning, not a refusal. */
  scopeGap: string[];
  resolved: boolean;
  needsDecision: boolean;
  /** False for a resolved-but-under-scoped binding: the resource lands inactive. */
  satisfiesActivation: boolean;
}

/**
 * The tenant's standing relationship with one catalog entry.
 *
 * Carries **no runtime ids**: a page of 100 entries × up to 100 ids each, to render
 * one badge. `lastJobId` is the path to them — that job's page enumerates every
 * resource it created, row by row.
 */
export interface ImportedEntrySummary {
  imported: boolean;
  liveResourceCount: number;
  /** Which destinations the live resources live in. */
  destinations: string[];
  lastJobId: string;
  lastVersion: string;
  lastImportedAt: string;
  firstImportedAt: string;
}

export interface FacetValue {
  value: string;
  count: number;
}

/**
 * A facet group. The axis is carried as a **value**, not as an object key,
 * because the response envelope camelCases keys and would rename
 * `content_type` to `contentType`.
 */
export interface FacetGroup {
  axis: FacetAxis;
  values: FacetValue[];
}

/**
 * Listing metadata. `degraded` is always present so one render path handles
 * both the primary and the fallback listing.
 */
export interface CatalogListSummary {
  facets: FacetGroup[];
  sort: CatalogSort;
  degraded: boolean;
  /** Features withdrawn by the degraded path — named, never inferred. */
  withdrawn?: string[];
  /** The ordering actually delivered. Declared because degraded is not by date. */
  ordering?: string;
  /** Partition legs that could not be served. Non-empty means a narrower set. */
  omittedPartitions?: string[];
  /**
   * Entries matching the current query, and entries visible unfiltered. Both
   * server-derived so the count line can read "2 of 2 · filtered from 8"
   * without the client counting anything. Absent in degraded mode, which
   * withdraws `total_count` — the frontend must not substitute a page length.
   */
  total?: number;
  unfilteredTotal?: number;
}

/**
 * The tenant's import eligibility for an entry — **computed by the server**.
 *
 * The frontend renders this verbatim and holds no eligibility logic. A
 * TypeScript copy of the gate list would be a second implementation of the server's region-gate
 * specification, and its failure mode is a page that offers an import the server
 * will refuse.
 */
export interface EntryEligibility {
  importable: boolean;
  outcome: 'allow' | 'not_found' | 'blocked';
  /** The gate that blocked, e.g. `region`. `null` when nothing blocked. */
  gate: string | null;
  /** Specifics that make the refusal actionable, from the server. */
  reason: string;
}

/** A release row for the version picker. Ordered newest-first by the server. */
/** What kind of change a release is. */
export type ChangeKind = 'feature' | 'fix' | 'dependency-bump' | 'breaking';

export interface ReleaseSummary {
  version: string;
  /** The day the version was released, widened to an ISO instant (from release.yaml). */
  releasedAt: string;
  /** What changed in this version (markdown). */
  releaseNotes?: string;
  changeKind?: ChangeKind | '';
  breaking?: boolean;
  publicationState: string;
}

/** A resolved resource in a release — declared range beside resolved version. */
export interface ResolvedResourceRef {
  resourceLogicalId: string;
  kind: string;
  standaloneResourceId: string;
  resourceVersion: string;
  declaredVersionRange?: string | null;
}

/** A normalized dependency edge (`{from, to, type}`) inside a release. */
export interface DependencyEdge {
  from: string;
  to: string;
  type: string;
}

/** A declared variable. Names are opaque identifiers and never case-transformed. */
export interface VariableDecl {
  name: string;
  type?: string;
  required?: boolean;
  default?: unknown;
  description?: string;
}

/** One node's integration binding requirement. */
export interface IntegrationBindingDecl {
  ref: string;
  provider: string;
  authType?: string;
  required?: boolean;
  requiredScopes?: string[];
}

/** A node requirement declared by a release. */
export interface NodeRequirementDecl {
  logicalNodeRef: string;
  nodeType: string;
  versionRange?: string;
  integrationBindings?: IntegrationBindingDecl[];
}

/** An entry root — a package or a standalone resource — plus its server answers. */
export interface EntryDetail {
  name: string;
  description?: string;
  category?: string;
  tags?: string[];
  publisher?: string;
  kind?: string;
  packageId?: string;
  standaloneResourceId?: string;
  latestReleaseVersion?: string | null;
  publicationState?: string;
  availabilityState?: string;
  requiredIntegrations?: string[];
  allowedRegions?: string[];
  requiredCapabilities?: string[];
  eligibility: EntryEligibility;
  releases: ReleaseSummary[];
  /** The artifact-root README: living documentation, markdown. */
  readmeMarkdown?: string;
  /** Same two fields the listing carries, so one badge path serves both. */
  imported?: boolean;
  importedEntry?: ImportedEntrySummary;
}

/** A published release's full resolved contents. */
export interface ReleaseDetail {
  name?: string;
  description?: string;
  packageId?: string;
  standaloneResourceId?: string;
  packageReleaseVersion?: string;
  resourceVersion?: string;
  resolvedResources?: ResolvedResourceRef[];
  dependencyEdges?: DependencyEdge[];
  variables?: VariableDecl[];
  nodeRequirements?: NodeRequirementDecl[];
  requiredIntegrations?: string[];
  /** Provenance (from release.yaml). */
  releasedAt?: string | null;
  releaseNotes?: string;
  changeKind?: ChangeKind | '';
  breaking?: boolean;
  sourceRepoUrl?: string | null;
  sourceCommitSha?: string | null;
  manifestChecksumSha256?: string;
  checksumSha256?: string;
  eligibility: EntryEligibility;
}

/** Selections keyed by axis. Absent axis means "no selection in that group". */
export type FacetSelections = Partial<Record<FacetAxis, string[]>>;

export interface CatalogQueryInput {
  q?: string;
  facets?: FacetSelections;
  sort?: CatalogSort;
  order?: CatalogSortOrder;
  cursor?: string;
  pageSize?: number;
}

/** Identity of an entry, whichever doc type it is. */
export function entryId(entry: CatalogEntry): string {
  return entry.packageId ?? entry.standaloneResourceId ?? entry.templateId ?? entry.name;
}

/** The version to display — external entries carry a release, internal a version. */
export function entryVersion(entry: CatalogEntry): string | null {
  return entry.latestReleaseVersion ?? entry.currentVersion ?? null;
}

/**
 * Total resources a package pulls in, or `null` when the server did not say.
 *
 * `null` rather than `0` for the unanswered case, and the distinction is load
 * bearing: a package with no resources would be a broken package, so rendering
 * "0 resources" for "the field is absent" would report a fault that does not
 * exist. Absent happens on the degraded path and on roots written before
 * `resource_counts`, so the caller omits the line instead.
 */
export function resourceTotal(entry: CatalogEntry): number | null {
  const counts = entry.resourceCounts;
  if (!counts) return null;
  const values = Object.values(counts).filter((value) => typeof value === 'number');
  if (values.length === 0) return null;
  return values.reduce((total, value) => total + value, 0);
}

// Import jobs (stories 2.10, 2.11)

/** The eleven job states. Byte-identical to the backend's `JobState`. */
export type JobState =
  | 'pending'
  | 'validating'
  | 'awaiting_bindings'
  /** An update waiting for a decision on each field both sides changed. */
  | 'awaiting_conflict_resolution'
  | 'in_progress'
  | 'completed'
  | 'partial_failed'
  | 'failed'
  | 'cancelled'
  | 'rolled_back'
  | 'partial_rolled_back';

/** Actions the **server** offered. The client never derives these. */
export type JobActionName = 'cancel' | 'retry' | 'rollback' | 'reactivate' | 'resolve_conflicts';

/** Whether a job is an import or an update of one. */
export type JobKind = 'import' | 'update' | 'uninstall';

/**
 * A resource as the **frozen plan** describes it — where it goes and when.
 *
 * Distinct from `JobResourceRow`, which is what *happened* to it. Both are keyed by
 * `resourceLogicalId` and the two are joined for display: the plan half is the
 * commitment a preview makes (UJ-1 step 4) and the outcome half is empty until the job
 * runs, which is why a preview that showed only the outcome half showed almost nothing.
 */
export interface PlannedResource {
  resourceLogicalId: string;
  kind: string;
  destination: string;
  sourceResourceId?: string;
  /** The exact version the import will use — pinned at plan time. */
  resolvedVersion?: string;
  declaredVersionRange?: string | null;
  /** Position in the topological order; everything at one level runs together. */
  level?: number;
  dependsOn?: string[];
  /** Which of the destination's create routes; `null` for a single-route one. */
  variant?: string | null;
  /**
   * Self-hosted models this resource cannot run without: its own, its package's, and
   * those of every resource it depends on.
   */
  models?: string[];
}

/** A declared variable as the plan carries it. */
export interface PlannedVariable {
  name: string;
  type?: string;
  required?: boolean;
  hasDefault?: boolean;
  default?: unknown;
  description?: string;
  enum?: unknown[] | null;
  supplied?: boolean;
  missing?: boolean;
  /**
   * Which resources declared it. A package's variable surface is the union over its
   * resources, so "what does this one affect" needs an answer — and on a package of any
   * size it is the difference between a name and a decision.
   */
  declaredBy?: string[];
  /** Which substitution surface it targets — `body` or `display_name`. */
  substituteInto?: string;
}

/**
 * The frozen plan, as far as any surface reads it.
 *
 * Deliberately not exhaustive and every field optional: the plan is persisted verbatim
 * and read by three surfaces, so a field this type does not know about must survive the
 * round trip rather than be dropped by a narrowing cast.
 */
export interface ImportPlanWire {
  entry?: { plane?: string; entryId?: string; version?: string };
  resources?: PlannedResource[];
  levels?: string[][];
  variables?: PlannedVariable[];
  bindings?: unknown[];
  missingVariables?: string[];
  unresolvedBindings?: string[];
  wouldPark?: boolean;
  /**
   * Publishing defects the planner found — two resources declaring the same variable
   * with different types or conflicting defaults. Preview is the only place a user can
   * see them, which is the whole reason the planner reports rather than resolves them.
   */
  warnings?: string[];
  /**
   * Self-hosted models the import needs, one row per model, gathered from the package,
   * its resources and every resource the import pulls in. A missing one is installed with
   * the import; an unmet one does not park it.
   */
  modelRequirements?: PlannedModelRequirement[];
  unmetModelRequirements?: string[];
  /** Models the import cannot install as planned. A submit is refused (`TEMPLATE-036`). */
  modelBlockers?: Array<{ modelId: string; reason: string; message: string }>;
}

export interface PlannedModelRequirement {
  modelId: string;
  versionRange: string;
  /** `unknown` means the installed models could not be read, not that none are installed. */
  /**
   * What the import will do about it, as a Models Service dry run answered for the
   * importing user. `unknown`: it could not be asked. `conflict`: two resources need it at
   * ranges no one version satisfies. `admin_required`, `unavailable`, `waiting`, `refused`
   * and `conflict` refuse the submit.
   */
  status:
    | 'met'
    | 'install'
    | 'upgrade'
    | 'pending'
    | 'admin_required'
    | 'unavailable'
    | 'waiting'
    | 'refused'
    | 'unknown'
    | 'conflict';
  /** The installed version for `met`; the version an install or upgrade would reach. */
  installedVersion: string | null;
  /** The resources that declared it. */
  requiredBy?: string[];
  detail?: string | null;
  message: string;
}

/** One self-hosted model a running job needs, as the job last heard from the Models Service. */
export interface JobModelState {
  modelId: string;
  versionRange?: string;
  requiredBy?: string[];
  /** `waiting` while it installs; `failed` ends the wait and fails the import. */
  state: 'waiting' | 'ready' | 'failed';
  action?: string;
  version?: string | null;
  reason?: string | null;
  detail?: string | null;
}

/** One resource row on a job. All three persisted axes plus the projected status. */
export interface JobResourceRow {
  resourceLogicalId: string;
  /** The projected presentation status — rollback wins, then update, then creation. */
  status: string;
  createStatus: string;
  rollbackStatus: string;
  /**
   * The update axis. Absent on an import job, which never writes it.
   *
   * Declared because `JobStatusPill` needs all three axes to tint a row: without it the
   * pill calls `tierForResourceStatus(state, rollbackStatus)` and an `updated` row
   * resolves to the neutral fallback — grey, indistinguishable from `pending`, on the
   * one row class the whole update surface exists to report.
   */
  updateStatus?: string;
  runtimeResourceId?: string | null;
  possiblyCreated?: boolean;
  errorCode?: string | null;
  errorMessage?: string | null;
  /**
   * An explanation for an outcome that **succeeded** — "the target version changes
   * nothing here", "kept this tenant's version". Separate from `errorMessage` so a
   * surface never has to infer severity from which field is populated.
   */
  note?: string | null;
  /** The self-hosted models this resource is held off for while they install. */
  waitingForModels?: string[];
}

/**
 * Derived counts, keyed by presentation status plus `total`.
 *
 * Server-derived: counts are never stored and never recomputed here, because a
 * separately-summed strip is how "3 created, 1 not attempted" comes to appear beside
 * four created rows.
 *
 * **camelCase, because the response envelope camelCases keys recursively.** The
 * backend builds this dict keyed by its `ResourceStatus` *values*
 * (`created_inactive`), and `to_camel_case_dict` then renames every key on the
 * way out. Declared in snake_case here, the multi-word counts read `undefined`
 * at runtime — silently, since the single-word ones (`created`, `failed`,
 * `total`) are identical in both spellings and were the only ones any surface
 * rendered. Found the moment the first multi-word count got a consumer.
 *
 * Note the asymmetry with `statusTiers`, which keys by `created_inactive`: those
 * are status *values*, and values are never transformed.
 */
export interface JobCounts {
  total: number;
  pending: number;
  created: number;
  createdInactive: number;
  /** Already running before this import, which adopted it rather than duplicating it. */
  reused: number;
  failed: number;
  skipped: number;
  deleted: number;
  retainedModifiedSinceImport: number;
  refused: number;
  notDeletedNeverCreated: number;
  notDeletedNeverAttempted: number;
  /** Removed by a deploy-time declared supersede, not by a rollback. */
  superseded: number;
  /** Created by this job and kept on rollback because another installation uses it. */
  retainedShared: number;
  // The update axis. Present on every counts block because `resource_counts` keys by
  // the whole ResourceStatus vocabulary, and a missing property here reads `undefined`
  // at runtime — falsy, so the surface renders as though the count were zero.
  /** Updated in place; the runtime id did not change. */
  updated: number;
  /** New in the target version, so created by the update. */
  added: number;
  /** The target version changes nothing here. */
  unchanged: number;
  /** The tenant chose to stay on the version they already run. */
  skippedKeptMine: number;
  /** Still running, but the template no longer ships it. */
  orphaned: number;
  /** Both the author and the tenant changed the same field. */
  conflict: number;
  /** Released as the last consumer and removed. */
  removed: number;
  /** Already installed by another entry, and now shared with this one. */
  adopted: number;
}

export interface ImportJob {
  jobId: string | null;
  state: JobState;
  /** Terminal **and** nothing in flight. The poll stops on this, not state. */
  settled: boolean;
  /**
   * The frozen plan. Typed loosely on purpose — `ImportPlanWire` names the fields
   * surfaces read while `Record<string, unknown>` kept everything else surviving the
   * round trip; the intersection gets both.
   */
  plan: ImportPlanWire & Record<string, unknown>;
  resourceStates: JobResourceRow[];
  counts: JobCounts;
  eligibility: EntryEligibility | null;
  availableActions: JobActionName[];
  /**
   * One row per (node, requirement) — the *resolution*, not the plan's declaration.
   * Separate from `plan.bindings` because the plan is frozen at submission and the
   * answers arrive later; this is the two folded together on read.
   */
  bindingRequirements: BindingRequirement[];
  /** One row per self-hosted model the plan needs. Empty on a preview. */
  models?: JobModelState[];
  /**
   * Exactly what a rollback would delete — server-computed and the same
   * predicate the rollback machine runs, so the confirmation the user saw and the set
   * that gets removed come from one function. A client-side "rows that look created"
   * predicate would omit `possibly_created`, the one class whose omission turns a lost
   * create response into a permanent orphan.
   */
  rollbackCandidates: string[];
  /** Optimistic-concurrency stamp; an older response is discarded. */
  version: number;
  activeAction: string;
  inFlightTasks: number;
  warnings: string[];
  performedBy: string;
  createdAt: string;
  updatedAt: string;
  /** `import` unless this job is an update. Absent on a preview, which is neither. */
  kind?: JobKind;
  /** Present on an update job: the frozen plan plus the decisions taken. */
  update?: UpdateParameters;
  /** Present on a preview envelope only. */
  preview?: boolean;
  /**
   * Present on a preview envelope only: per resource, whether the install will create
   * it, adopt the tenant's existing shared copy, upgrade that copy, or is blocked.
   */
  installation?: InstallationPlanSummary;
  location?: string;
}

// Shared installations

/** What the install does with one shared resource. Byte-identical to `domain.resolution.Action`. */
export type ResolutionAction = 'create' | 'adopt' | 'upgrade' | 'release' | 'blocked';

/** Why an install is blocked. Byte-identical to `domain.resolution.BlockReason`. */
export type BlockReason =
  | 'incompatible_consumer'
  | 'installed_too_new'
  | 'platform_managed'
  | 'unmanaged_conflict'
  | 'resource_busy'
  | 'no_published_version'
  | 'private_not_allowed'
  | 'archived_in_destination'
  | 'upgrade_refused';

/** Upgrading `installation` to `upgradeTo` would clear the blocker; `null` = no release would. */
export interface ResolutionRemedy {
  installation: string;
  upgradeTo: string | null;
}

export interface ResolutionBlocker {
  reason: BlockReason;
  message: string;
  blocking: string[];
  remedies: ResolutionRemedy[];
}

/**
 * One installation that uses a shared resource. `pinned` means the final version is the
 * exact one that installation's release was published against; `declared` means it is
 * inside the installation's declared range but was never shipped together with it.
 */
export interface ConsumerImpact {
  installation: string;
  logicalId: string;
  declaredRange: string;
  pinnedVersion: string;
  compatibility: 'pinned' | 'declared';
}

export interface ResourceResolution {
  logicalId: string | null;
  kind: string;
  resourceRef: string;
  resourceKey: string;
  action: ResolutionAction;
  fromVersion: string | null;
  toVersion: string | null;
  impacts: ConsumerImpact[];
  blocker: ResolutionBlocker | null;
  lastConsumer: boolean;
  heldBackBy: string[];
  /**
   * `upgrade` only: an earlier uninstall retired this resource and the install publishes the
   * release onto the identity it still holds. Optional: older servers do not send it.
   */
  revive?: boolean;
}

export interface InstallationPlanSummary {
  /** `plane:entryId`. */
  installation: string;
  intent: 'install' | 'upgrade' | 'uninstall';
  executable: boolean;
  resolution: { resources: ResourceResolution[] };
  blockers: ResourceResolution[];
  installedVersion: string | null;
}

/** One tenant's installation of one catalog entry. */
export interface Installation {
  installation: string;
  plane: string;
  entryId: string;
  version: string;
  state: 'installing' | 'installed' | 'upgrading' | 'uninstalling' | 'partial';
  installed: boolean;
  liveResourceCount: number;
  resources?: Array<{
    logicalId: string;
    resourceKey: string;
    runtimeResourceId: string | null;
    destination: string | null;
  }>;
  destinations: string[];
  systemInstalled: boolean;
  lastJobId: string;
  lastImportedAt: string;
  updatedAt: string;
  installedResources?: InstalledResource[];
}

/** The tenant's one copy of a catalog resource, and who uses it. */
export interface InstalledResource {
  resourceKey: string;
  kind: string;
  resourceRef: string;
  destination: string;
  scope: 'tenant' | 'platform';
  runtimeResourceId: string;
  version: string;
  state: 'pending' | 'live' | 'upgrading' | 'retained' | 'removed';
  consumers: Array<{
    installation: string;
    logicalId: string;
    declaredRange: string;
    pinnedVersion: string;
  }>;
  busy: boolean;
}

// Update (templates-update-planner)

/**
 * What an update intends to do with one resource. Byte-identical to the backend's
 * `Disposition`.
 *
 * `removed_from_template` is the one worth reading twice: the resource **keeps
 * running**. An update changes resources and never removes one, so this is a
 * report that the template stopped maintaining it, not a deletion.
 */
export type UpdateDisposition =
  'add' | 'adopt' | 'update' | 'unchanged' | 'removed_from_template' | 'conflict' | 'refused';

/** How an update lands, per destination's own version model. */
export type UpdateVerb = 'new_version' | 'patch_and_redeploy' | 'patch_in_place' | 'none';

/** What a user may decide about a conflicted resource. Never auto-resolved. */
export type UpdateChoice = 'keep_mine' | 'take_theirs' | 'merge';

/** One leaf path that differs between two documents. */
export interface FieldChange {
  path: string;
  before?: unknown;
  after?: unknown;
  kind: 'added' | 'removed' | 'changed';
}

/** One leaf path both the author and the tenant changed, differently. */
export interface FieldConflict {
  path: string;
  base?: unknown;
  theirs?: unknown;
  target?: unknown;
}

export interface UpdateResourcePlan {
  resourceLogicalId: string;
  kind: string;
  destination: string;
  disposition: UpdateDisposition;
  /**
   * The author's human name for this resource — "Review System Prompt", not
   * `prompt.review.system`. Empty when the release could not be read, in which case the
   * surface falls back to the logical id: correct, and the join key, just unfriendly.
   *
   * On the row because the client has nothing to look it up with — the resource has no
   * catalog page of its own, and the entry's name is the package's, not this resource's.
   */
  displayName: string;
  /** `null` when the resource is new in the target version. */
  runtimeResourceId: string | null;
  variant: string | null;
  fromVersion: string;
  toVersion: string;
  sourceResourceId: string;
  updateVerb: UpdateVerb;
  /** `false` for agents — `PATCH` has no version axis, so there is nothing to revert to. */
  reversible: boolean;
  /** What the **author** changed. Tenant-independent. */
  templateChanges: FieldChange[];
  /** What the **tenant** changed. */
  tenantDrift: FieldChange[];
  conflicts: FieldConflict[];
  /** Governed paths the destination's item route did not report. Blocks `merge`. */
  unobservable: string[];
  /**
   * Paths the author and the tenant both moved **to the same value**. Reported because
   * it is the difference between "40 fields changed" and "40 fields changed, 38 of
   * which you already have".
   */
  converged: string[];
  precondition: Record<string, unknown>;
  /** Server-computed. The client never decides which choices are safe. */
  availableChoices: UpdateChoice[];
  reason: string;
  level: number;
  dependsOn: string[];
}

export interface UpdatePlan {
  fromEntry: { plane: string; entryId: string; version: string; ownerTenantId?: string };
  /** The pinned target, never "latest". */
  toVersion: string;
  sourceJobId: string;
  resources: UpdateResourcePlan[];
  levels: string[][];
  conflicted: string[];
  refused: string[];
  orphaned: string[];
  /** Resources whose update cannot be undone — agents, in practice. */
  irreversible: string[];
  /** Cannot be submitted as it stands: something needs a decision first. */
  blocked: boolean;
  isNoop: boolean;
  warnings: string[];
  /**
   * Present on the preview response only, and `true` there.
   *
   * The preview returns the plan **flat and marked**, the same convention the import
   * preview follows — not wrapped as `{ update: ... }`, which would collide with the
   * job read's `update` field (an `UpdateParameters`, whose plan is a level deeper).
   */
  preview?: boolean;
}

export interface UpdateParameters {
  sourceJobId: string;
  fromVersion: string;
  toVersion: string;
  choices: Record<string, UpdateChoice>;
  plan: UpdatePlan;
  /** Pre-update values of the fields an irreversible update overwrote. */
  preUpdateSnapshots: Record<string, Record<string, unknown>>;
}

/** A list row. Deliberately lighter than the job — the plan is a detail read. */
export interface ImportJobSummary {
  jobId: string;
  state: JobState;
  settled: boolean;
  entry: { plane?: string; entryId?: string; version?: string };
  counts: JobCounts;
  availableActions: JobActionName[];
  warnings: string[];
  performedBy: string;
  /** Deploy-time hydration created this, rather than a person. */
  systemActor?: boolean;
  /**
   * `import` or `update`. On the row because the two report different axes — an
   * update's resources land as `updated`/`unchanged`/`orphaned` and almost never as
   * `created` — so one progress formula cannot serve both.
   */
  kind?: JobKind;
  createdAt: string;
  updatedAt: string;
  version: number;
}

/** The tenant-wide strip, computed over the whole partition. */
export interface ImportsListSummary {
  running: number;
  awaitingInput: number;
  needsRecovery: number;
  concurrencyUsed: number;
  concurrencyLimit: number;
}
