/**
 * Types for the platform service console.
 *
 * The console half of what used to be one `service-health` feature. The health half
 * is gone: it aggregated two hardcoded backing services and called the result
 * "platform health" while reporting nothing about the 22 domains that do the work.
 * That job now belongs to `features/platform/observability`, where OpenSearch and
 * Neptune are two components among many rather than the entire model.
 */

import type { HealthBand, Lifecycle } from '@/shared/types/health';

/**
 * The backing services that expose a console.
 *
 * `s3vectors` is the other half of the vector plane: OpenSearch holds the `vec-osm-*`
 * indexes, S3 Vectors holds the `vec-s3-*` ones. It differs from its two siblings in
 * having no free-form command shell — its console is a closed set of read operations,
 * so there is no mutation to guard.
 */
export type ServiceId = 'opensearch' | 'neptune' | 's3vectors';

/** One S3 Vector index as the bucket lists it. */
export interface S3VectorIndex {
  indexName: string;
  indexArn?: string;
  vectorBucketName?: string;
  creationTime?: string;
}

export interface S3VectorsIndexesResponse {
  bucket: string;
  indexes: S3VectorIndex[];
}

/**
 * One index's geometry.
 *
 * Fixed at creation in S3 Vectors — dimension, distance metric and data type cannot
 * be altered — so this is the authoritative answer to "what vector space is this",
 * and `dimension` is what says whether a vector in hand can query it at all.
 */
export interface S3VectorIndexDetail {
  indexName?: string;
  indexArn?: string;
  dimension?: number;
  distanceMetric?: string;
  dataType?: string;
  creationTime?: string;
  metadataConfiguration?: { nonFilterableMetadataKeys?: string[] };
}

export interface S3VectorIndexDetailResponse {
  index: S3VectorIndexDetail;
}

/** A bounded nearest-neighbour query against one S3 Vector index. */
export interface S3VectorsQueryRequest {
  index: string;
  topK?: number;
  /** Search from an existing vector's key — the mode an operator actually uses. */
  key?: string;
  /** An explicit query vector, for the rare case one is to hand. */
  vector?: number[];
  /** A metadata filter in S3 Vectors' own syntax, passed through verbatim. */
  filter?: Record<string, unknown>;
}

/** One neighbour returned by a query. */
export interface S3VectorHit {
  key: string;
  distance?: number;
  metadata?: Record<string, unknown>;
}

export interface S3VectorsQueryResult {
  index: string;
  topK: number;
  /** The key the query resolved to, when the caller searched by key. */
  queriedKey?: string | null;
  vectors: S3VectorHit[];
}

/** A parameter required by a preset diagnostic tool. */
export interface PresetToolParam {
  name: string;
  label: string;
  required: boolean;
  type: string;
}

/** Metadata for a preset diagnostic tool. */
export interface PresetTool {
  id: string;
  name: string;
  description: string;
  parameters: PresetToolParam[];
}

/** A free-form OpenSearch REST request. */
export interface OpenSearchQueryRequest {
  method: string;
  path: string;
  body?: unknown;
}

/** A free-form Neptune openCypher query. */
export interface NeptuneQueryRequest {
  query: string;
  parameters?: Record<string, unknown>;
  crossTenant?: boolean;
}

/** Envelope returned by console + preset execution endpoints. */
export interface ConsoleResult {
  ok?: boolean;
  status?: number | null;
  statusCode?: number | null;
  tookMs?: number;
  response?: unknown;
  result?: unknown;
  error?: string;
  truncated?: boolean;
}

/**
 * One backing service's own health summary.
 *
 * Still read, from the per-service `platform/services/{id}/health` endpoints, and
 * shown inline next to the query box rather than as a dashboard. The reason is
 * narrow and practical: knowing a cluster is red *before* running a query against
 * it saves interpreting a timeout as a query bug.
 */
export interface ServiceHealthSummary {
  id: string;
  name: string;
  band: HealthBand;
  lifecycle: Lifecycle;
  /**
   * The upstream word, verbatim — an OpenSearch cluster colour, or Neptune's own
   * status. Kept alongside the band because the band deliberately collapses
   * distinctions the operator running a query wants: `yellow` and `red` are both
   * problems, but only one of them means the query cannot succeed.
   */
  rawStatus?: string | null;
  metrics?: Record<string, unknown>;
  error?: string | null;
}
