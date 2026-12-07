/**
 * Search providers — the tenant's externally-owned retrieval lane.
 *
 * Today one kind: an Amazon Bedrock managed Knowledge Base embedding the tenant's
 * viewing proxies with TwelveLabs Marengo 3.0. One per tenant; provisioned by the
 * platform when an operator adds it; queryable through a `provider` channel on a
 * search profile once its first sync completes.
 *
 * Mirrors `backend/src/search/api/routes/providers.py`.
 */

export const PROVIDER_KIND_BEDROCK_MANAGED_KB = 'bedrock_managed_kb';

export type ProviderStatus =
  'provisioning' | 'initial_sync' | 'ready' | 'syncing' | 'failed' | 'deleting';

export type SegmentationMethod = 'dynamic' | 'fixed';

/** Reranking inside the knowledge base. `none` is the default and the recommendation. */
export type KbRerankMode = 'none' | 'cohere';

export interface SegmentationSettings {
  method: SegmentationMethod;
  durationSec: number;
}

export interface SearchProviderSettings {
  audioSegmentation: SegmentationSettings;
  videoSegmentation: SegmentationSettings;
  includeImages: boolean;
  rerank: KbRerankMode;
  retrieveDepth: number;
}

export interface SearchProviderResources {
  knowledgeBaseId: string | null;
  knowledgeBaseArn: string | null;
  knowledgeBaseStatus: string | null;
  dataSourceId: string | null;
}

export interface SearchProviderSync {
  lastJobId: string | null;
  lastJobStatus: string | null;
  startedAt: string | null;
  completedAt: string | null;
  documentsIndexed: number | null;
  documentsFailed: number | null;
  inProgress: boolean;
}

export interface SearchProvider {
  providerId: string;
  kind: string;
  name: string;
  description: string;
  region: string;
  status: ProviderStatus;
  /** READY or SYNCING with a knowledge base id: a profile channel can retrieve. */
  queryable: boolean;
  lastError: string | null;
  settings: SearchProviderSettings;
  resources: SearchProviderResources;
  sync: SearchProviderSync;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
  revision: number;
}

/** Whether this Region can offer the provider at all; drives the add button's state. */
export interface ProviderAvailability {
  kind: string;
  available: boolean;
  region: string;
  supportedRegions: string[];
  reason: string | null;
}

export interface SearchProviderListSummary {
  availability: ProviderAvailability;
  limits: { maxProvidersPerTenant: number };
}

export interface CreateSearchProviderInput {
  name: string;
  description?: string;
  kind?: string;
  audioSegmentation?: Partial<SegmentationSettings>;
  videoSegmentation?: Partial<SegmentationSettings>;
  includeImages?: boolean;
  rerank?: KbRerankMode;
  retrieveDepth?: number;
}

/** Bedrock's bounds for a segment duration, in seconds. */
export const SEGMENT_DURATION_MIN_SEC = 1;
export const SEGMENT_DURATION_MAX_SEC = 30;
export const DEFAULT_SEGMENT_DURATION_SEC = 4;
