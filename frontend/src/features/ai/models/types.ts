/**
 * Models Service Types
 *
 * TypeScript interfaces for the Models Service frontend. The catalog is
 * alias-native: a single `Alias` entity (one route = passthrough, many
 * prioritized routes = rule-based routing) replaces the former
 * logical-model/router split. Providers, policy, and usage are unchanged.
 */

import type { BaseEntity } from '@/shared/api';

// Enums / Union Types

/** Provider-model lifecycle status (from the synced catalog). */
export type ModelStatus = 'active' | 'preview' | 'deprecated' | 'removed';
/** Alias lifecycle status. */
export type AliasStatus = 'active' | 'deprecated' | 'removed';
/**
 * Capabilities a model or alias can support.
 *
 * All but `transcribe` name what the model PRODUCES. `transcribe` names the
 * transformation (audio in, text out) because a speech-to-text model would
 * otherwise be indistinguishable from `chat`.
 */
export type Capability =
  'chat' | 'embed' | 'image' | 'audio' | 'video' | 'transcribe' | 'vision' | 'segment' | 'upscale';
/**
 * Must stay in sync with `ProviderTypeSchema` in
 * `backend/src/models/api/models.ts` — the API rejects an unlisted value, and a
 * value the API accepts but this union omits makes existing rows unrenderable.
 *
 * `aws-transcribe` was one such omission: the backend has accepted it since batch
 * transcription shipped, so a tenant with an Amazon Transcribe provider row had a
 * row this union could not type.
 */
export type ProviderType =
  | 'bedrock'
  | 'fireworks'
  | 'fal'
  | 'meta'
  | 'twelvelabs'
  | 'higgsfield'
  | 'elevenlabs'
  | 'aws-transcribe'
  | 'audioshake'
  | 'huggingface'
  | 'custom'
  | 'internal';
/**
 * Whether the PROVIDER ACCOUNT is entitled to a model, as the provider reports it
 * on each catalog sync. Absent on the wire means `enabled`.
 *
 * Deliberately separate from `unsupportedReason` ("Media Lake cannot call this
 * yet") and from `allowedByPolicy` (the tenant policy): each names a different
 * fix. `request_access` is resolved by asking the provider for access and then
 * syncing the provider's models, not by a Media Lake release or a policy edit.
 */
export type ModelAccess = 'enabled' | 'request_access';
export type PolicyMode = 'open' | 'allowlist' | 'blocklist';
export type JobStatus = 'queued' | 'processing' | 'succeeded' | 'failed';

// Alias (unified router/logical-model entity)

/** Thin pointer to a concrete provider model (hydrated from the catalog at resolve time). */
export interface ProviderModelPointer {
  providerId: ProviderType;
  providerModelId: string;
  region?: string;
}

/** Conditions that gate a route in a routed alias. Evaluated highest-priority-first. */
/**
 * How a multi-route alias orders its candidates. Mirrors the backend enum.
 * Conditions decide ELIGIBILITY under every strategy; the strategy only orders.
 */
export type RoutingStrategy = 'rule_based' | 'cost_optimized' | 'latency_optimized' | 'weighted';

export interface RouteConditions {
  priority: number;
  /** Traffic share under the `weighted` strategy (relative); ignored otherwise. */
  weight?: number;
  maxInputTokensLt?: number;
  tenantIdIn?: string[];
  latencyTier?: 'fast' | 'standard' | 'slow';
  costTierMax?: 'low' | 'medium' | 'high';
  tags?: string[];
}

/** A single alias route: a target plus optional match conditions (absent ⇒ passthrough). */
export interface AliasRoute {
  target: ProviderModelPointer;
  conditions?: RouteConditions;
  enabled?: boolean;
}

export interface RetryConfig {
  maxRetries: number;
  backoffMultiplier: number;
  initialDelayMs: number;
}

/**
 * A curated, tenant-unique alias. One route with no conditions is a
 * **passthrough**; multiple prioritized routes form a **rule-based router**.
 */
/** The fit check an alias write runs against its followers. */
export interface AliasFitCheck {
  checkedAt: string;
  followers: number;
  checked: number;
  unchecked: number;
  cannotRun: number;
  verdicts: {
    kind: 'prompt' | 'binding';
    promptId: string;
    promptVersion?: string | null;
    pipelineId?: string;
    nodeId?: string;
    pipelineName?: string;
    routes: {
      providerId: string;
      providerModelId: string;
      verdict: 'works' | 'works_with_adaptations' | 'cannot_run' | 'unchecked';
      reason?: string;
      adaptations: string[];
    }[];
  }[];
}

export interface Alias extends BaseEntity {
  aliasId: string;
  type: 'alias';
  displayName: string;
  description: string;
  capability: Capability;
  routingStrategy: RoutingStrategy;
  routes: AliasRoute[];
  retryConfig: RetryConfig;
  tags: string[];
  teamId: string | null;
  enabled: boolean;
  status: AliasStatus;
  /** Present on the create/update response when the fit check ran. */
  fitCheck?: AliasFitCheck;
  fitCheckSkippedBy?: string | null;
  fitCheckSkippedAt?: string | null;
  createdBy: string;
  version: number;
}

// Selectable (capability-filtered union for pickers)

export interface SelectableProviderModel {
  /** True when the provider may train on prompts and completions sent here. */
  trainsOnInput?: boolean;
  /**
   * Whether the tenant model policy would let an invocation of this model
   * through. Absent on older responses ⇒ treat as allowed. Pickers disable (not
   * hide) disallowed entries so a builder can see that policy withholds them.
   */
  allowedByPolicy?: boolean;
  /**
   * Present when the catalog lists this model but the service cannot invoke it
   * (e.g. WebSocket-only or a voice changer). Pickers show it disabled with its
   * own label, never selectable.
   */
  unsupportedReason?: string;
  /**
   * True when the provider account is not entitled to this model (the catalog
   * row's `access` is `request_access`). Disabled in pickers with its own label:
   * the fix is to request access from the provider and sync, which is neither a
   * Media Lake gap nor a policy decision.
   */
  accessRequired?: boolean;
  kind: 'providerModel';
  providerId: ProviderType;
  providerModelId: string;
  displayName: string;
  region?: string;
  status: ModelStatus;
  capabilities: Capability[];
  /**
   * What an embedding model can be asked for; `null` when it has no family, scope or
   * segmentation surface. Drives the node panel's `model_capability` bindings.
   */
  embeddingCapabilities?: EmbeddingCapabilities | null;
  /** The modalities an embedding model answers inline (`embed` models only). */
  syncModalities?: string[];
}

/** An embedding model's askable surface (`EmbeddingCapabilitySpec`, `bedrock-families.ts`). */
export interface EmbeddingCapabilities {
  families: string[];
  defaultFamilies: string[];
  scopes: string[];
  segmentationMethods: string[];
  supportsFused: boolean;
  /** Present when the model emits one dimension and exposes no choice. */
  fixedDimension?: number;
}

export interface SelectableAlias {
  kind: 'alias';
  aliasId: string;
  displayName: string;
  capability: Capability;
  status: AliasStatus;
}

export type SelectableItem = SelectableProviderModel | SelectableAlias;

// Provider

export interface ProviderConfig {
  autoSyncModels: boolean;
  endpoint?: string;
  region?: string;
  /** Hugging Face settings; the card reads the full view from `/huggingface`. */
  huggingface?: Partial<HuggingFaceSettings>;
}

// Hugging Face

/** Whether a downstream may train on what is sent to it. `unknown` is refused until accepted. */
export type TrainsOnInputPosture = 'true' | 'false' | 'unknown';

export interface HuggingFaceSettings {
  allowedDownstream: string[];
  allowedModels: string[];
  billingMode: 'personal' | 'organization';
  billTo?: string;
}

export interface HuggingFacePostureAcceptance {
  acceptedBy: string;
  acceptedAt: string;
  trainsOnInput: TrainsOnInputPosture;
}

export interface HuggingFaceDownstreamView {
  id: string;
  company: string | null;
  trainsOnInput: TrainsOnInputPosture;
  retention: string | null;
  sources: string[];
  reviewedAt: string | null;
  allowed: boolean;
  /** True when the posture is not `false`: an admin must accept it before the downstream is used. */
  needsAcceptance: boolean;
  acceptance: HuggingFacePostureAcceptance | null;
}

export interface HuggingFaceRemoteModel {
  repo: string;
  task: string;
  trust: HuggingFaceTrust;
  license: string;
  downstreams?: string[];
}

/**
 * How a model got into the catalog: `tested` (exercised in a gate), `reviewed` (listed by
 * Media Lake after review), or `unreviewed` (added by an administrator to the allowlist).
 */
export type HuggingFaceTrust = 'tested' | 'reviewed' | 'unreviewed';

export interface HuggingFaceSettingsView {
  providerId: string;
  billingMode: 'personal' | 'organization';
  billTo: string | null;
  billingByDownstream: 'unknown';
  tokenCheck: {
    checkedAt: string;
    ok: boolean;
    tokenRole: string | null;
    inferencePermission: boolean;
    orgMember: boolean | null;
    reason: string | null;
  } | null;
  allowedDownstream: string[];
  allowedModels: string[];
  downstreams: HuggingFaceDownstreamView[];
  recommendation: {
    version: number;
    byTaskGroup: { images: string[]; video: string[]; speech: string[] };
    downstreams: Array<{
      id: string;
      company: string | null;
      trainsOnInput: TrainsOnInputPosture;
      needsAcceptance: boolean;
    }>;
    appliedVersion: number | null;
    changedSinceApplied: boolean;
  };
  remoteModels: HuggingFaceRemoteModel[];
}

/** A patch to the settings, sent as `config.huggingface` on the provider update. */
export interface HuggingFaceSettingsPatch {
  allowedDownstream?: string[];
  allowedModels?: string[];
  billingMode?: 'personal' | 'organization';
  billTo?: string | null;
  acceptPosture?: string[];
  revokePosture?: string[];
  useRecommended?: number;
}

export interface Provider extends BaseEntity {
  providerId: string;
  /**
   * The provider's type, under its wire name. The API sends the type as `type`;
   * this interface used to declare it as `providerType` (and `type` as the
   * literal `'provider'`), so every view that read `providerType` showed nothing.
   */
  type: ProviderType;
  displayName: string;
  description: string;
  config: ProviderConfig;
  isSystem: boolean;
  status: 'active' | 'inactive' | 'error';
  modelCount: number;
  /** Set by the catalog-sync worker when a sync completes (wire field name). */
  lastSyncedAt?: string;
}

/**
 * A raw provider model auto-discovered during catalog sync. Read-only in the
 * UI: providers own model availability; aliases only point at these.
 */
export interface ProviderModel {
  providerId: string;
  tenantId?: string;
  providerModelId: string;
  modelName: string;
  providerName: string;
  region: string;
  /** Lowercased on the wire (bedrock syncs "TEXT", fal syncs "text"). */
  inputModalities: string[];
  outputModalities: string[];
  responseStreamingSupported: boolean;
  /** True when the provider may train on prompts and completions sent here. */
  trainsOnInput?: boolean;
  /** Hugging Face rows: the pinned repo and downstream, and how the model got into the catalog. */
  huggingface?: {
    repo: string;
    downstream: string;
    mappedId: string;
    task: string;
    trust: HuggingFaceTrust;
    license: string;
  };
  inferenceTypesSupported: string[];
  status: ModelStatus;
  lastSyncedAt: string;
  /** Derived server-side from the modalities. */
  capabilities?: Capability[];
  /**
   * The smoke tests the service can run against this model, computed
   * server-side. The Test Model dialog offers exactly these.
   */
  supportedTestTypes?: ModelTestType[];
  /**
   * Why a synchronous test of this model is impossible, when it is (a
   * bidirectional speech model, async video generation, a provisioned-only
   * variant, or an operation slower than the request budget).
   */
  testBlocked?: { code: string; message: string; hint: string };
  /**
   * Why the integration cannot invoke this model, when it cannot (ElevenLabs
   * voice changer / voice design / realtime). Listed so policy can govern it,
   * shown as "Not supported yet" rather than as a plain Active model.
   */
  unsupportedReason?: string;
  /** Provider account entitlement. Absent means `enabled`. */
  access?: ModelAccess;
  /**
   * The provider's own grouping (`instrumentStemSeparation`, `speechSeparation`,
   * `postProduction`, …). Provider data, not a Media Lake enum.
   */
  category?: string;
  description?: string;
  /**
   * The provider's price in ITS OWN credits per minute of source audio
   * (AudioShake). A provider currency, not USD, and not comparable across
   * providers.
   */
  creditsPerMinute?: number;
  /** Longest source the provider accepts for this model, in seconds. */
  maxDurationSeconds?: number;
  outputFormats?: string[];
  supportedLanguages?: string[];
  /**
   * Machine price of a self-hosted model, USD per compute second. A model installed on a
   * pool of instance types carries one `tiers` entry per type.
   */
  pricing?: {
    perComputeSecond?: number;
    tiers?: Record<string, { perComputeSecond?: number }>;
  };
}

/** Sortable columns on the provider-model catalog grid (backend sort_by). */
export type ProviderModelSortField =
  'name' | 'provider_id' | 'provider_name' | 'status' | 'last_synced_at';

/**
 * Server-side query for the model catalog (`GET /models/provider-models` and
 * `GET /models/providers/{id}/models`). Keys are the wire query params.
 */
/**
 * Catalog filters, in frontend (camelCase) form.
 *
 * Translated to the API's snake_case query parameters by `providerModelParams`
 * — the wire contract is snake_case, frontend types are not.
 */
export interface ProviderModelFilters {
  q?: string;
  /** INFERENCE provider — the platform serving the model (bedrock, fal, …). */
  providerId?: string;
  /** MODEL provider — who publishes the model (Anthropic, Amazon, …). */
  modelProvider?: string;
  status?: ModelStatus;
  inputModality?: string;
  outputModality?: string;
  capability?: Capability;
  streaming?: boolean;
  access?: ModelAccess;
  sortBy?: ProviderModelSortField;
  sortOrder?: 'asc' | 'desc';
}

/** One filterable value plus how many models carry it. */
export interface FacetValue {
  value: string;
  count: number;
}

/**
 * The provider values present in the catalog, on both axes.
 *
 * Kept separate because they answer different questions: "what platform serves
 * this?" versus "who made this?". A publisher appears on several platforms, and
 * a platform serves several publishers.
 */
export interface ProviderModelFacets {
  inferenceProviders: FacetValue[];
  modelProviders: FacetValue[];
}

// Model testing

/** Test types supported by `POST /models/test`. */
export type ModelTestType =
  | 'chat'
  | 'multimodal'
  | 'embed'
  | 'transcribe'
  | 'video-analyze'
  | 'image-generate'
  | 'image-edit'
  | 'rerank'
  /** ElevenLabs text-to-speech / sound effects — short prompt, audio out. */
  | 'audio-generate'
  /**
   * Enlarge a video or image (`POST /models/upscale`, an asynchronous job). Not served by
   * `POST /models/test`: offered for models that declare the `upscale` capability.
   */
  | 'upscale';

export interface TestModelInput {
  providerId: string;
  providerModelId: string;
  region?: string;
  testType?: ModelTestType;
  prompt?: string;
  maxTokens?: number;
  media?: {
    url: string;
    mediaType: 'image' | 'video' | 'audio' | 'document';
    assetId?: string;
    /** The asset's `s3://` location — some destinations read S3, not HTTP. */
    s3Uri?: string;
    bucketOwner?: string;
  };
}

/** Structured verdict from `POST /models/test`. */
export interface TestModelResult {
  ok: boolean;
  testType: ModelTestType;
  latencyMs: number;
  provider: { id: string; modelId: string; region: string };
  output?: {
    textPreview?: string;
    embeddingDimensions?: number;
    imageGenerated?: boolean;
    /** Size of generated audio (audio-generate); the bytes themselves are not returned. */
    audioBytes?: number;
    contentType?: string | null;
    segmentCount?: number;
    language?: string | null;
  };
  usage?: UsageQuantities;
  error?: { code: string; message: string; hint?: string };
}

// Policy

/**
 * The tenant's model access policy — a singleton per tenant.
 *
 * Mirrors `ModelPolicy` in `backend/src/models/domain/models.ts`. It does NOT
 * extend `BaseEntity`: the backend item carries `updatedAt`/`updatedBy` but no
 * `createdAt`, and pretending otherwise would type a field that is never on the
 * wire.
 *
 * Patterns in `allowedModels` / `blockedModels` are `{provider}/{modelId-glob}`
 * with `*` wildcards, matched by the backend's `globMatch`.
 */
export interface ModelPolicy {
  tenantId: string;
  mode: PolicyMode;
  allowedModels: string[];
  blockedModels: string[];
  allowCustomModels: boolean;
  /**
   * Whether models the provider may train on are permitted. Absent on policies
   * written before the field existed; the backend reads absence as `false`.
   */
  allowTrainingEligibleModels?: boolean;
  /**
   * Whether a Bedrock model with no inference profile in the deployment's
   * geography may be routed through its `global.` cross-Region profile, which can
   * process the request in any commercial AWS Region. Absent on policies written
   * before the field existed; the backend reads absence as `false` and refuses
   * such a model with `GLOBAL_INFERENCE_NOT_ALLOWED`.
   */
  allowGlobalCrossRegionInference?: boolean;
  /**
   * Governance: refuse direct provider-model references so every invocation
   * goes through a named alias. Absent reads as `false`.
   */
  requireNamedAlias?: boolean;
  /** Runtime models: the location IDs a call may run in. Absent or empty: anywhere. */
  allowedLocations?: string[];
  /** Runtime models: the jurisdictions a call may run in (for example `EU`). */
  allowedJurisdictions?: string[];
  updatedBy: string;
  updatedAt: string;
}

/**
 * Write shape for `POST`/`PATCH /models/policies`. Mirrors `UpdatePolicySchema`.
 * The backend replaces the whole policy on every write (it is a singleton, not a
 * partial merge), so every field is sent every time.
 */
export interface UpdatePolicyInput {
  mode: PolicyMode;
  allowedModels: string[];
  blockedModels: string[];
  allowCustomModels: boolean;
  allowTrainingEligibleModels: boolean;
  allowGlobalCrossRegionInference: boolean;
  requireNamedAlias: boolean;
  /** Sent back unchanged: the write replaces the whole policy (runtime-model routing). */
  allowedLocations: string[];
  allowedJurisdictions: string[];
}

// Usage / Invocation

/**
 * Measured billable quantities, keyed by billing unit.
 *
 * Every field optional because ABSENT means not measured, which is distinct from a
 * measured zero: a transcription reports `audioSeconds` and no token fields at
 * all, and rendering a bare "0 tokens" for it would read as "this call did
 * nothing" for work that was really billed per second.
 */
export interface UsageQuantities {
  inputTokens?: number;
  outputTokens?: number;
  cacheReadTokens?: number;
  cacheWriteTokens?: number;
  /** Tokens carrying speech, billed at their own rate by speech-to-speech models. */
  speechInputTokens?: number;
  speechOutputTokens?: number;
  images?: number;
  megapixels?: number;
  inferenceSteps?: number;
  audioSeconds?: number;
  videoSeconds?: number;
  characters?: number;
  computeSeconds?: number;
  /** Artifacts produced, for endpoints priced per generation rather than per image. */
  outputs?: number;
  requests?: number;
  /**
   * Provider-reported credits (AudioShake). A provider currency, not USD, and not
   * comparable across providers.
   */
  credits?: number;
}

export interface InvocationRecord {
  id: string;
  tenantId: string;
  logicalModelId: string;
  providerId: string;
  providerModelId: string;
  usage: UsageQuantities;
  totalCost: number | null;
  latencyMs: number;
  status: 'success' | 'error';
  createdAt: string;
}

export interface UsageSummary {
  invocationCount: number;
  /** Per-unit totals; a unit nobody measured is absent, not zero. */
  usage: UsageQuantities;
  /**
   * Exact decimal STRING in USD, never a number.
   *
   * The backend accumulates in integer pico-dollars and stringifies, because
   * summing USD floats compounds binary-float error into the figure a customer is
   * billed against. Format it with `formatCurrency`; do NOT parse and re-add it.
   */
  totalCost: string | null;
  currency: string;
  /**
   * Invocations whose cost could not be resolved, counted rather than summed.
   *
   * `totalCost` alone cannot express a partial answer: it is `null` only when
   * NOTHING priced, so a window where 3 of 5 invocations priced reported the sum
   * of 3 as though it were the sum of 5. This is what makes an understated total
   * visible instead of silent.
   */
  unpricedCount?: number;
  /**
   * Which rate source produced the priced spend, as a LIST so the source names
   * survive the response serializer's key camel-casing.
   *
   * `curated` means an operator-maintained override was applied instead of the
   * published AWS rate — worth surfacing, because that is exactly where a stale
   * or wrong rate hides.
   */
  pricingSources?: { source: string; invocations: number }[];
}

/** Per-model usage breakdown returned alongside the summary. */
export interface UsageByModel {
  /** The reference the caller named — usually an alias id. */
  modelId: string;
  /**
   * Which alias, when one was named. `null` for a direct provider-model
   * reference — distinct from "the alias happens to share the model's name".
   */
  aliasId?: string | null;
  provider: string;
  /**
   * The model the reference RESOLVED to. Its own field because one alias can
   * resolve to several targets (re-pointed, or fanned out by rule_based routing),
   * and the rate that produced the cost belongs to this id.
   */
  providerModelId?: string;
  invocationCount: number;
  usage: UsageQuantities;
  /** Exact decimal string; `null` means unpriced, never free. */
  totalCost: string | null;
  currency: string;
  /** This model's invocations that could not be priced. Never folded in. */
  unpricedCount?: number;
}

/** Full `GET /models/usage` payload (the data envelope contents). */
export interface UsageResponse {
  summary: UsageSummary;
  byModel: UsageByModel[];
  /**
   * Model spend grouped by the service that drove it, biggest first.
   *
   * `sourceService` is a request header, so it is what a caller CLAIMED to be
   * rather than an authenticated identity — useful for attribution, not for
   * billing enforcement. Calls that carried no source service appear in an
   * explicit `unattributed` bucket, so these rows always sum to
   * `summary.totalCost`.
   */
  byCaller: UsageByCaller[];
}

/**
 * A single invocation as returned by `GET /models/invocations`.
 *
 * `totalCost` is a NUMBER here, not the decimal string the aggregates use: this
 * is one record's own cost passed through as persisted, not a sum, so there is no
 * accumulated float error to avoid. `null` means unpriced, never free.
 */
export interface ModelInvocationRecord {
  invocationId: string;
  modelId: string;
  /** Which alias was named, or `null` for a direct provider-model reference. */
  aliasId?: string | null;
  /** Which route of a multi-route alias resolved, when one did. */
  routeIndex?: number | null;
  provider: string;
  providerModelId: string;
  region: string;
  invocationType: string;
  mode: 'sync' | 'async';
  /** Absent when no caller claimed the invocation. */
  sourceService?: string;
  status: 'success' | 'error';
  errorCode: string | null;
  /** Only the units this invocation actually measured. */
  usage: UsageQuantities;
  totalCost: number | null;
  currency: string;
  /**
   * Why `totalCost` is null — `PRICING_UNAVAILABLE`, `UNPRICED_UNIT`,
   * `USAGE_UNAVAILABLE` or `USAGE_INVALID`. Each names a different fix, which is
   * why they are not collapsed into one flag.
   */
  unpricedReason?: string;
  /** Units the amount is missing for, when it is missing. */
  unpricedUnits?: string[];
  pricingSource?: string;
  latencyMs: number;
  executedAt: string;
}

/** One calling service's share of model spend. */
export interface UsageByCaller {
  sourceService: string;
  invocationCount: number;
  usage: UsageQuantities;
  /** Exact decimal string. `null` means unpriced, never free. */
  totalCost: string | null;
  currency: string;
  /** This caller's invocations that could not be priced. Never folded in. */
  unpricedCount?: number;
}

export type CostGranularity = 'month' | 'day';

/** Aggregated durable cost summary (USD) from `GET /models/usage/cost`. */
export interface CostSummary {
  invocationCount: number;
  inputTokens: number;
  outputTokens: number;
  /**
   * Exact decimal STRING in USD, never a number.
   *
   * The backend accumulates in integer pico-dollars and stringifies, because
   * summing USD floats compounds binary-float error into the figure a customer is
   * billed against. Format it with `formatCurrency`; do NOT parse and re-add it.
   */
  totalCost: string;
  currency: string;
}

/** Durable cost broken down by provider model. */
export interface CostByModel {
  providerModelId: string;
  provider: string;
  invocationCount: number;
  inputTokens: number;
  outputTokens: number;
  /** Exact decimal string in USD. */
  totalCost: string;
  currency: string;
}

/** Durable cost for a single period ("yyyy-MM" or "yyyy-MM-dd"). */
export interface CostByPeriod {
  period: string;
  invocationCount: number;
  inputTokens: number;
  outputTokens: number;
  /** Exact decimal string in USD. */
  totalCost: string;
  currency: string;
}

/** Full `GET /models/usage/cost` payload (the data envelope contents). */
export interface CostResponse {
  granularity: CostGranularity;
  from: string | null;
  to: string | null;
  summary: CostSummary;
  byModel: CostByModel[];
  byPeriod: CostByPeriod[];
}

// CRUD Inputs

export interface CreateAliasInput {
  /** Derived server-side from `displayName` when omitted; send to pin a known handle. */
  aliasId?: string;
  displayName: string;
  description?: string;
  capability: Capability;
  routingStrategy?: RoutingStrategy;
  routes: AliasRoute[];
  retryConfig?: Partial<RetryConfig>;
  tags?: string[];
  teamId?: string | null;
  enabled?: boolean;
}

export interface UpdateAliasInput {
  displayName?: string;
  description?: string;
  capability?: Capability;
  routingStrategy?: RoutingStrategy;
  routes?: AliasRoute[];
  retryConfig?: Partial<RetryConfig>;
  tags?: string[];
  teamId?: string | null;
  enabled?: boolean;
  status?: AliasStatus;
}

export interface CreateProviderInput {
  /** Always equals `type` — adapters, model refs and templates address a provider by type. Server-derived. */
  providerId?: string;
  type: ProviderType;
  displayName: string;
  description?: string;
  credentialRef?: string;
  config?: Partial<ProviderConfig>;
}

export interface UpdateProviderInput {
  displayName?: string;
  description?: string;
  config?: Partial<Omit<ProviderConfig, 'huggingface'>> & {
    huggingface?: HuggingFaceSettingsPatch;
  };
}

// Filters

export interface AliasFilters {
  status?: AliasStatus;
  capabilities?: Capability;
  search?: string;
}

export interface ProviderFilters {
  providerType?: ProviderType;
  status?: string;
}

export interface PolicyFilters {
  mode?: PolicyMode;
}

export interface UsageFilters {
  modelId?: string;
  period?: string;
}

// ─── Self-hosted runtime models ─────────

/** One Version of an installation (`GET /models/runtime/{id}`). */
export interface RuntimeVersion {
  version: string;
  status: string;
  license?: string;
  sourceCommit?: string;
  trust?: HuggingFaceTrust;
}

export interface RuntimeDeploymentSummary {
  deploymentId: string;
  locationId: string;
  status: string;
  statusReason?: string;
  errorCode?: string;
  profile?: string;
  driverId?: string;
  imageKey?: string;
  currentVersion?: string | null;
  desiredVersion?: string;
  role?: 'active' | 'passive' | string;
  priority?: number;
  weight?: number;
}

/** A placement member (`placement.members[]`). */
export interface RuntimePlacementMember {
  locationId: string;
  profile: string;
  driver: string;
  imageKey: string;
  role: string;
  priority: number;
  weight: number;
}

export interface RuntimePlacementSummary {
  policyVersion: number;
  strategy: 'single' | 'active-active' | 'active-passive' | string;
  minReady: number;
  planDeadline: string;
  members: RuntimePlacementMember[];
  failoverMode?: string;
  failoverUnhealthyFor?: string | null;
  followLocationSet?: boolean;
  onPartialFailure?: string;
  /** The policy's waves: location IDs, or `"*"` for every member no earlier wave named. */
  waves?: RuntimePolicyWave[];
  abort?: RuntimeAbortThresholds;
  /** An absent key is unconstrained. */
  constraints?: RuntimePlacementConstraints;
}

export interface RuntimePolicyWave {
  name: string;
  members: string[] | '*';
  deadline: string;
  bake?: string | null;
}

export interface RuntimeAbortThresholds {
  maxFailedDeployments?: number;
  maxErrorRatePct?: number;
  window?: string;
}

export interface RuntimePlacementConstraints {
  allowedJurisdictions?: string[];
  allowedResidencyTags?: string[];
  maxCrossRegionTransferGBPerDay?: number;
  maxAddedLatencyMs?: number;
  maxMonthlyCostUsd?: number;
}

/** The placement policy a client proposes in a `placement-change` preview. */
export interface RuntimePlacementPolicyBody {
  strategy: string;
  members: RuntimePlacementMember[];
  minReady: number;
  onPartialFailure: string;
  followLocationSet: boolean;
  failover: { mode: string; unhealthyFor?: string };
  rollout: { waves: RuntimePolicyWave[]; planDeadline: string; abort: RuntimeAbortThresholds };
  constraints: RuntimePlacementConstraints;
}

/** One live Deployment in the model × location matrix (`GET /models/runtime/matrix`). */
export interface RuntimeMatrixCell {
  locationId: string;
  deploymentId: string;
  driver: string;
  imageKey: string;
  profile: string;
  role: string;
  version?: string;
  status: string;
  statusReason?: string;
  region?: string;
  instanceType?: string;
  /** Absent: unpriced. */
  runtimePerHourUsd?: number | null;
  oneInstanceMonthUsd?: number | null;
  storagePerMonthUsd?: number | null;
}

export interface RuntimeMatrix {
  locations: { locationId: string; region?: string; status: string }[];
  rows: {
    installationId: string;
    displayName?: string;
    displaySlug: string;
    status: string;
    cells: RuntimeMatrixCell[];
  }[];
  /** Absent part: some cell in the location is unpriced. */
  locationTotals: Record<
    string,
    { oneInstanceMonthUsd?: number | null; storagePerMonthUsd?: number | null }
  >;
}

export interface RuntimeRolloutWave {
  name: string;
  members: string[];
  state: string;
  deadline: string;
  bake?: string | null;
  startedAt?: string | null;
}

/** One member's outcome in a Rollout: never a physical name, only resource kinds. */
export interface RuntimeRolloutMember {
  deploymentId: string;
  locationId: string;
  driverId: string;
  status: string;
  currentVersion?: string | null;
  errorCode?: string | null;
  statusReason?: string | null;
  resources: string[];
  billing: boolean;
}

/** A Rollout. Open: running, baking, aborting, rolling_back, rollback_failed. */
export interface RuntimeRollout {
  rolloutId: string;
  operation: string;
  status: string;
  planId?: string | null;
  previewId?: string | null;
  fromVersion?: string | null;
  toVersion?: string | null;
  currentWave: number;
  waves: RuntimeRolloutWave[];
  planDeadline: string;
  startedAt: string;
  deadlineAt?: string | null;
  errorCode?: string | null;
  statusReason?: string | null;
  members?: RuntimeRolloutMember[];
}

/** A pending `followLocationSet` plan. */
export interface RuntimePlan {
  installationId: string;
  planId: string;
  status: string;
  reason?: string | null;
  add: RuntimePlacementMember[];
  remove: string[];
  createdAt: string;
  expiresAt: string;
}

/** An installed self-hosted model (`GET /models/runtime`). */
export interface RuntimeInstallation {
  installationId: string;
  /** Installed and kept current by the platform (the search intent router); never listed. */
  platformManaged?: boolean;
  sourceKey: string;
  providerModelId: string;
  modelId: string;
  variant: string;
  displaySlug: string;
  desiredVersion: string;
  status: string;
  installedBy?: string;
  installedAt?: string;
  versions: RuntimeVersion[];
  deployments: RuntimeDeploymentSummary[];
  placement?: RuntimePlacementSummary;
  rollouts?: RuntimeRollout[];
  pendingPlans?: RuntimePlan[];
}

/** A reviewed import entry (`GET /models/runtime/hub-catalog`). */
/** How a serving profile runs: the home placement member it uses and its kind. */
export interface HubServing {
  driver: string;
  imageKey: string;
  kind: 'endpoint' | 'lambda';
  billing: 'instance_hour' | 'invocation_duration' | string;
  memoryMb?: number;
  timeoutSeconds?: number;
}

/** A licence by name, with its text and whether it limits commercial use. */
export interface LicenseInfo {
  name: string;
  url: string;
  commercialUse: 'allowed' | 'restricted' | 'non-commercial';
  note?: string | null;
}

export interface HubCatalogEntry {
  repo: string;
  variant: string;
  revision: string;
  task: string;
  profile: string;
  instanceType?: string;
  /** Every instance the weights fit, the fitted one first; an install may name another. */
  instanceChoices?: string[];
  license: string;
  licenseInfo?: LicenseInfo | null;
  trust: 'tested' | 'reviewed';
  reviewedAt: string;
  trustEvidence?: Record<string, unknown>;
  sizeBytes: number;
  fileCount: number;
  /** Repositories installed with this model (a ControlNet beside its base); sizes include them. */
  companions?: {
    repo: string;
    revision: string;
    mount: string;
    license: string;
    sizeBytes: number;
    fileCount: number;
  }[];
  serving?: HubServing;
  /** Whether the home region offers `instanceType`; absent when not checked. */
  instanceOffered?: boolean | null;
  installation?: {
    installationId: string;
    status: string;
    version: string;
    upgradeAvailable: boolean;
  };
}

/** A built-in model package the platform ships (`GET /models/runtime/packages`). */
export interface PackageCatalogEntry {
  modelId: string;
  /** The newest shipped release; an install names it. */
  version: string;
  name: string;
  description: string;
  capability: string;
  license: string;
  licenseInfo?: LicenseInfo | null;
  variant?: string;
  serving?: HubServing;
  instanceType?: string;
  instanceChoices?: string[];
  instanceOffered?: boolean | null;
  installation?: {
    installationId: string;
    status: string;
    version: string;
    upgradeAvailable: boolean;
  };
}

export interface HubCatalog {
  items: HubCatalogEntry[];
  adminImportEnabled: boolean;
}

/** One vetting refusal: the code, the rule it applies and, when there is something
 * an admin can do (a gated repository's terms), the steps with their links. */
export interface HubPreflightRefusal {
  code: string;
  rule: string;
  message: string;
  help?: { modelUrl?: string; tokensUrl?: string; gatedReposUrl?: string; steps?: string[] };
}

export interface HubPreflight {
  preflightId: string;
  operation: 'install' | 'upgrade';
  status: 'running' | 'passed' | 'refused' | 'failed' | 'consumed' | 'expired';
  repo: string;
  revision: string;
  profile: string;
  variant: string;
  adminImport: boolean;
  tokenUsed?: boolean;
  expiresAt: string;
  result: {
    license?: string;
    gated?: boolean;
    refusals?: HubPreflightRefusal[];
    fit?: { weightBytes: number; headroomBytes: number; limitBytes: number; instanceType?: string };
  };
  serving?: HubServing;
}

export interface HubPreflightInput {
  operation: 'install' | 'upgrade';
  installationId?: string;
  source: {
    type: 'huggingface';
    repo: string;
    revision?: string;
    variant?: string;
    /** Required for an admin import; a catalog entry fixes its own. */
    profile?: string;
  };
}

/** What a preview member costs while it runs: instance type and on-demand rate. */
export interface PreviewEstimates {
  instanceType?: string;
  runtimePerHourUsd?: number;
  fixedPerMonthUsd?: number;
}

export interface PlacementPreview {
  previewId: string;
  operation?: string;
  status: 'applicable' | 'refused' | string;
  targetVersion?: string;
  refusal?: { code: string; message: string };
  /** `MIN_READY_VIOLATION`, `COST_UNPRICED`, `BUDGET_SOFT_BREACH`. */
  warnings?: string[];
  members?: {
    locationId?: string;
    role?: string;
    accepted?: boolean;
    refusalCode?: string;
    message?: string;
    estimates?: PreviewEstimates;
  }[];
  estimates?: PreviewEstimates;
}

// ─── Runtime-model locations ──────

export type RuntimeLocationStatus =
  | 'registering'
  | 'probing'
  | 'enabled'
  | 'disabled'
  | 'degraded'
  | 'decommissioning'
  | 'cleanup_pending'
  | 'cleanup_abandoned'
  | 'decommissioned';

export interface RuntimeLocation {
  locationId: string;
  kind: 'home' | 'satellite';
  partition: string;
  accountId?: string | null;
  region?: string | null;
  status: RuntimeLocationStatus;
  enabledDrivers: { id: string; versionRange: string }[];
  networkProfile?: string | null;
  residency: { jurisdictions: string[]; tags: string[] };
  recordVersion: number;
  satelliteAttachment?: string | null;
}

export interface RuntimeLocationHealth {
  locationId: string;
  status: RuntimeLocationStatus;
  probe?: { status?: string; probedAt?: string } | null;
  signed?: { seq?: number; observedAt?: string } | null;
  foundation: { version?: string | null; phase?: string | null; reason?: string | null };
}

/** A `PLATFORM` satellite a location can attach to (`?owner=platform`). */
export interface PlatformSatellite {
  satelliteId?: string;
  accountId?: string;
  region: string;
  status: string;
  type: string;
  displayName?: string;
}

// Upscale (`POST /models/upscale`, then `GET /models/jobs/{jobId}`)

export type UpscaleTask = 'video-upscale' | 'image-upscale';
export type UpscaleColorFix = 'wavelet' | 'adain' | 'none';

/**
 * The options the request schema accepts. Exactly one of `resolution` (target short
 * side, px) and `scale` (factor) is sent.
 */
export interface UpscaleOptions {
  resolution?: number;
  scale?: number;
  maxResolution?: number;
  seed?: number;
  colorFix?: UpscaleColorFix;
}

export interface UpscaleInput {
  providerId: string;
  providerModelId: string;
  region?: string;
  task: UpscaleTask;
  assetId: string;
  options: UpscaleOptions;
}

/** `POST /models/upscale` accepted (202). */
export interface UpscaleSubmitted {
  jobId: string;
  status: string;
  statusUrl?: string;
  estimatedCompletionSeconds?: number;
}

export type UpscaleJobStatus = 'queued' | 'processing' | 'succeeded' | 'failed';

/** The stored output of an upscale job, as `GET /models/jobs/{jobId}` presigns it. */
export interface UpscaleMediaOutput {
  url?: string;
  s3Key?: string;
  contentType?: string;
  width?: number;
  height?: number;
  frames?: number;
  fps?: number;
  durationSeconds?: number;
  sizeBytes?: number;
}

/** `GET /models/jobs/{jobId}`, the parts the upscale flow reads. */
export interface UpscaleJob {
  jobId: string;
  status: UpscaleJobStatus;
  result?: { error?: { code?: string; message?: string } } & Record<string, unknown>;
  mediaOutputs?: UpscaleMediaOutput[] | null;
  /** `totalCost` is null when the model has no price. */
  cost?: { totalCost?: number | null; currency?: string; reason?: string } | null;
  usage?: { computeSeconds?: number; videoSeconds?: number; images?: number } | null;
}
