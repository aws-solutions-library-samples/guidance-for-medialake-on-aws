/**
 * Search Index Management — Type Definitions
 *
 * Core types for the search index management feature.
 * Maps to the SEARCH_INDEX record in the Config DynamoDB table.
 */

import type { BaseEntity } from '@/shared/api';

// Union types (enums)

export type IndexType = 'keyword' | 'vector';

export type StorageBackend = 'opensearch' | 's3_vector';

export type IndexStatus =
  'pending' | 'creating' | 'active' | 'failed' | 'deactivated' | 'deleting' | 'deleted';

/** A per-tenant content index's reconciler state (absent on a registry index). */
export type ContentIndexState =
  'provisioning' | 'pending-schemas' | 'active' | 'refused-capacity' | 'tombstoned';

/** The content-index family a system index belongs to. */
export type ContentIndexFamily = 'assets' | 'entities' | 'vectors';

export type Modality = 'video' | 'image' | 'audio' | 'text';

export type SimilarityMetric = 'l2' | 'cosine' | 'euclidean';

export type ProvisioningMode = 'system' | 'admin';

export type AnalyzerType = 'standard' | 'custom';

// Nested config types

export interface KeywordConfig {
  schemaId: string;
  schemaVersion?: number;
  analyzerType?: AnalyzerType;
  fieldMappings?: Record<string, string>;
}

export interface HnswConfig {
  m?: number;
  efConstruction?: number;
  efSearch?: number;
}

export interface S3VectorConfig {
  dataType?: string;
}

export interface VectorConfig {
  modality: Modality;
  dimensions: number;
  similarityMetric: SimilarityMetric;
  modelId?: string;
  modelVersion?: string;
  hnswConfig?: HnswConfig;
  s3VectorConfig?: S3VectorConfig;
}

// Main entity

export interface SearchIndex extends BaseEntity {
  indexId: string;
  entityType: string;
  name: string;
  description?: string;
  indexType: IndexType;
  status: IndexStatus;
  storageBackend: StorageBackend;
  physicalIndexName?: string;
  provisioningMode: ProvisioningMode;
  isSystem: boolean;
  isDefault: boolean;
  keywordConfig?: KeywordConfig;
  vectorConfig?: VectorConfig;
  createdBy: string;
  updatedBy: string;
  version: number;
  provisionedAt?: string;
  errorMessage?: string;
  /** Set only on a per-tenant content index. */
  family?: ContentIndexFamily;
  /** The reconciler's state, which `status` maps coarsely; set only on a content index. */
  state?: ContentIndexState;
}

// Input types

export interface CreateSearchIndexInput {
  name: string;
  description?: string;
  indexType: IndexType;
  storageBackend: StorageBackend;
  keywordConfig?: Omit<KeywordConfig, 'fieldMappings'>;
  vectorConfig?: Omit<VectorConfig, 'hnswConfig' | 's3VectorConfig'>;
}

export interface UpdateSearchIndexInput {
  name?: string;
  description?: string;
  version: number;
}

// Filter types

export interface SearchIndexFilters {
  indexType?: IndexType;
  status?: IndexStatus;
  storageBackend?: StorageBackend;
}

// Vector index registry
//
// A SEPARATE record type from `SearchIndex`, served by `GET
// /indexes/vector-indexes`, and separate for a reason worth stating: the two are
// not variants of one thing. A `SearchIndex` is a lexical projection whose
// identity is its schema; a `VectorIndex` is a vector SPACE whose identity is the
// triple (modality, representation, granularity) plus its geometry — which is
// exactly why a query vector from one must never be matched against another.
//
// These records carry the metadata the search-index registry has no place for:
// what the source media is, which aspect of it was embedded, how wide the vectors
// are, and which store holds them.

/** Which aspect of the source was embedded — "the type of vector". */
export type Representation = 'visual' | 'audio' | 'speech' | 'text' | 'multimodal';

/** What the vector covers. */
export type Granularity = 'asset' | 'segment' | 'frame' | 'region';

/** HNSW / geometry parameters. Part of index identity, not tuning trivia. */
export interface VectorGeometry {
  dimension: number;
  similarityMetric: SimilarityMetric;
  engine?: string;
  method?: string;
  parameters?: Record<string, string>;
}

export interface VectorIndex {
  indexId: string;
  ordinal: number;
  slug: string;
  name: string;
  description: string;
  modality: Modality;
  representation: Representation;
  granularity: Granularity;
  /**
   * The model space this index holds (`marengo-3.0`, `marengo-3.5`). Width alone does
   * not identify a space: both Marengo generations are 512-d and incompatible.
   */
  embeddingSpace?: string | null;
  /** The models this index expects vectors from; a query must use the same one. */
  expectedModels?: { modelId?: string; modelVersion?: string; providerId?: string }[];
  geometry: VectorGeometry;
  /** The vector store holding it — OpenSearch k-NN or S3 Vectors. */
  backend: StorageBackend;
  revision: number;
  status: IndexStatus;
  isSystem: boolean;
  provisioningMode: ProvisioningMode;
  /** The concrete revision index. Aliases move; this does not. */
  concreteIndex: string | null;
  readAlias: string | null;
  writeAlias: string | null;
  s3IndexName: string | null;
  acceptsWrites: boolean;
  isReadable: boolean;
  createdAt: string;
  updatedAt: string;
  version: number;
  errorMessage: string | null;
}

export interface VectorIndexFilters {
  modality?: Modality;
  representation?: Representation;
  granularity?: Granularity;
}
