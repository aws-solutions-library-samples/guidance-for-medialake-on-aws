/**
 * Agents feature types, (docs/api/agents.yaml).
 *
 * Agent bodies and versions, skills and their versions, tool definitions and
 * runs. Cost types mirror GET /agents/cost and GET /agents/{agentId}/cost.
 */

export type OwnerScope = 'platform' | 'tenant' | 'team' | 'user';

/** Agent status. */
export type AgentStatus = 'draft' | 'active' | 'disabled' | 'retired';

/** Agent: the agent body. Its behaviour lives on its versions. */
export interface Agent {
  id: string;
  ownerScope: OwnerScope;
  displayName: string;
  capabilities: string[];
  defaultVersion: string | null;
  status: AgentStatus;
  systemManaged: boolean;
  modelSummary?: { allActiveChatProfiles?: boolean; modelProfileCount?: number };
}

export interface SkillRef {
  skillId: string;
  version: string;
}

export type SupportedModels = { rule: 'all-active-chat-profiles' } | { modelProfileIds: string[] };

/** AgentVersion: immutable once published. */
export interface AgentVersion {
  version: string;
  digest?: string;
  instructions: string;
  promptRefs?: string[];
  skillRefs: SkillRef[];
  directToolIds: string[];
  supportedModels: SupportedModels;
  defaultModelProfileId: string;
  acceptsUserSuppliedTools?: boolean;
  retrievalPolicy?: Record<string, unknown> | null;
  limits?: { maxInvocations?: number; maxDurationSeconds?: number; maxDelegationDepth?: number };
  releaseNotes?: string;
}

export interface PublishAgentVersionRequest {
  instructions: string;
  supportedModels: SupportedModels;
  defaultModelProfileId: string;
  skillRefs?: SkillRef[];
  directToolIds?: string[];
  /** Publishing requires all three. */
  limits: { maxInvocations: number; maxDurationSeconds: number; maxDelegationDepth: number };
  releaseNotes?: string;
}

export type SkillStatus = 'draft' | 'active' | 'retired';

/** Skill. */
export interface Skill {
  id: string;
  ownerScope: OwnerScope;
  teamId?: string | null;
  name: string;
  status: SkillStatus | string;
  defaultVersion: string | null;
  /** The default version's description: what the skill does and when to use it. */
  description?: string | null;
  requestedToolIds: string[];
}

/** A text file of a skill version, under references/. */
export interface SkillReference {
  path: string;
  content: string;
}

/** SkillVersion, on the Agent Skills standard (SKILL.md). */
export interface SkillVersion {
  version: string;
  digest?: string;
  name?: string;
  description: string;
  instructions: string;
  references?: SkillReference[];
  requestedToolIds: string[];
  license?: string | null;
  compatibility?: string | null;
  metadata?: Record<string, string>;
  /** Authoring advice from the API (length limits); never a refusal. */
  warnings?: string[];
}

/** SkillMd: a version exported as Agent Skills files. */
export interface SkillMdExport {
  fileName: 'SKILL.md';
  skillMd: string;
  references: SkillReference[];
}

/** ToolDefinition (the tool catalogue). */
export interface ToolDefinition {
  id: string;
  serverId: string;
  name: string;
  description?: string;
  effectClass: string;
  approvalNeed: 'never' | 'policy' | 'always';
  status: string;
  version: string;
}

/** ModelProfile, as the version form needs it. */
export interface ModelProfile {
  id: string;
  displayName: string;
  providerModelId: string;
  status?: 'active' | 'retired';
  chat?: boolean;
}

export type RunKind = 'chat' | 'task' | 'child' | 'external';

/** Run, as the run tables read it. */
export interface Run {
  id: string;
  kind: RunKind;
  status: string;
  terminalReason?: string | null;
  agentId?: string | null;
  agentVersion?: string | null;
  modelProfileId?: string | null;
  sessionId?: string | null;
  startedAt: string;
  endedAt?: string | null;
  usageSummary?: {
    inputTokens?: number;
    outputTokens?: number;
    cost?: number | string | null;
    currency?: string | null;
    pricePending?: boolean;
  };
}

/** A run with its agent name resolved, for a cross-agent table. */
export interface RunRow extends Run {
  agentName?: string;
}

export interface Page<T> {
  items: T[];
  pagination: { nextCursor: string | null; hasMore: boolean; pageSize: number };
}

/**
 * One dimension's slice of an agent's spend.
 *
 * `amount` is a STRING, not a number. A per-token cost is routinely in the 1e-8
 * range, and `JSON.parse` on a float is where that precision dies — the backend
 * deliberately serialises `Decimal` as a plain-notation string for this reason.
 * It is parsed only at the moment of formatting, never accumulated as a float.
 */
export interface AgentCostDimension {
  dimension: string;
  count: number;
  amount: string;
  /** Facts in this dimension with no rate available. Never folded into `amount`. */
  unpriced: number;
}

/** `GET /agents/{id}/cost` — the hot window only. */
export interface AgentCost {
  agentId: string;
  total: string;
  currency: string;
  factCount: number;
  /**
   * Consumption that happened but could not be priced. Surfaced separately
   * because adding it to the total as zero would report a discount that never
   * happened, and hiding it would make unattributed spend invisible.
   */
  unpricedCount: number;
  dimensions: AgentCostDimension[];
  /** `"hot"` — longer history lives in the warm and conformed cold tiers. */
  window: string;
  /** The range the backend actually applied; empty when unbounded. */
  from?: string;
  to?: string;
  /**
   * Currencies present in the facts that could NOT be added to `total`.
   * Non-empty means the backend refused to blend currencies and counted the
   * extras as unpriced, rather than reporting a sum it would have to mislabel.
   */
  currencyConflicts?: string[];
}

/** One agent's slice of the domain-wide rollup. */
export interface DomainCostAgent {
  agentId: string;
  count: number;
  amount: string;
  /** Facts for this agent with no rate available. Never folded into `amount`. */
  unpriced: number;
}

/**
 * A rollup row with its agent name already resolved.
 *
 * The name is carried in the DATA rather than looked up by a closure passed to the
 * column builder, because the grid memoizes its columns: a closure captured on
 * the first render keeps whatever the name map held then. The cost rollup resolves
 * before the agent list does, so that closure was empty and every row rendered its
 * raw id forever. Data changes propagate; memoized column closures do not.
 */
export interface DomainCostAgentRow extends DomainCostAgent {
  agentName: string;
}

/**
 * `GET /agents/cost` — spend across EVERY agent in the tenant.
 *
 * The same shape as {@link AgentCost} plus a per-agent breakdown, because it is
 * the same `summarize()` on the backend at a wider scope. It answers "what is
 * this domain costing and which agents drive it", which the per-agent endpoint
 * structurally cannot: approximating it client-side means one request per agent
 * and a total that silently shrinks as agents are added.
 */
export interface DomainCost {
  total: string;
  currency: string;
  factCount: number;
  unpricedCount: number;
  /** Distinct agents that recorded any cost in the window. */
  agentCount: number;
  /** Descending by spend, so the biggest driver reads first. */
  agents: DomainCostAgent[];
  dimensions: AgentCostDimension[];
  window: string;
  from?: string;
  to?: string;
  currencyConflicts?: string[];
}

/** AgentDeployment (operators only). */
export type DeploymentHealth = 'healthy' | 'degraded' | 'unhealthy' | 'unknown';
export type DeploymentStatus = 'active' | 'draining' | 'retired';

export interface AgentDeployment {
  id: string;
  version: string;
  runtimeProfileId: string;
  framework: string;
  inbound: 'jwt' | 'iam';
  protocol: 'agui' | 'http' | 'a2a' | 'mcp';
  qualifier: string;
  region: string;
  weight: number;
  tenantRouting: string[];
  health: DeploymentHealth;
  status: DeploymentStatus;
}

export interface CreateDeploymentRequest {
  version: string;
  runtimeProfileId: string;
  qualifier?: string;
  region?: string;
  weight?: number;
  tenantRouting?: string[];
}

export interface DeploymentPatch {
  weight?: number;
  tenantRouting?: string[];
  status?: DeploymentStatus;
}

/** RuntimeProfile (operators only). */
export interface RuntimeProfile {
  id: string;
  kind: string;
  framework: string;
  inbound: 'jwt' | 'iam';
  protocol: string;
  ready: boolean;
  features?: string[];
}

// Invocation records: main's three-tier read facade. Fabric runs write them, one
// per run, keyed by the run id.
export interface InvocationRecord {
  invocationId: string;
  agentId: string;
  revisionId: string;
  sessionId?: string | null;
  correlationId: string;
  principalId: string;
  kind: 'interactive' | 'task';
  status: string;
  toolsAllowed: string[];
  toolsAttempted: string[];
  inputTokens: number;
  outputTokens: number;
  durationMs: number;
  modelId: string;
  outcome: string;
  startedAt: string;
  completedAt?: string | null;
  /**
   * What the cost ledger says this run cost. `null` is unpriced, never free.
   *
   * A decimal STRING, formatted and never re-added: the backend summed it from
   * the cost facts in exact decimals, and re-accumulating per-run amounts in
   * JavaScript floats would drift from the ledger this mirrors.
   */
  costAmount?: string | null;
  costCurrency?: string;
  /**
   * How many cost facts this run's amount was summed from.
   *
   * Zero on a run that used tokens means the spend report and the completion
   * report did not both land, so this run's money is missing from the totals.
   * Surfaced rather than hidden: it is the one state where spend under-reports
   * while every screen still looks healthy.
   */
  costFactCount?: number;
  costUnpricedCount?: number;
}

/**
 * An invocation with its agent name resolved, for a cross-agent list.
 *
 * The name is carried on the row rather than looked up by a closure in the column
 * builder, for the same reason as {@link DomainCostAgentRow}: the grid memoizes
 * columns, and a closure captured before the agent list resolves keeps an empty
 * map. Optional, so the per-agent monitoring tab can pass plain records.
 */
export interface InvocationRow extends InvocationRecord {
  agentName?: string;
}
