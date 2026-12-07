/**
 * Satellite Region Types
 * TypeScript interfaces for the Multi-Region & Multi-Account feature.
 */

import type { HealthBand, Lifecycle } from '@/shared/types/health';

// Enums

export type SatelliteType =
  'same-account' | 'cross-account-same-region' | 'cross-account-cross-region';

export type SatelliteStatus =
  | 'pending'
  | 'validating'
  | 'provisioning'
  | 'active'
  | 'degraded'
  | 'decommissioning'
  | 'decommissioned'
  | 'failed';

export type SyncStatus = 'current' | 'syncing' | 'stale' | 'failed';

// Sub-Types

export interface ProxyRegionConfig {
  region: string;
  proxyLambdaArn?: string;
  transferBucket?: string;
  availableServices: string[];
  status: 'pending' | 'active' | 'error';
}

// Satellite Record

export interface SatelliteRecord {
  id: string;
  satelliteId: string;
  tenantId: string;
  region: string;
  accountId: string;
  displayName: string;
  description?: string;
  type: SatelliteType;
  status: SatelliteStatus;
  managedBy: 'app' | 'cdk';
  provisioningRoleArn?: string;
  executionRoleArn?: string;
  externalId?: string;
  deployedStackVersion?: string;
  eventBusArn?: string;
  artifactBucket?: string;
  pipelineIOBucket?: string;
  layers?: Record<string, string>;
  layerSyncStatus: SyncStatus;
  artifactSyncStatus: SyncStatus;
  proxyRegions?: ProxyRegionConfig[];
  activeConnectors: number;
  activePipelines: number;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
}

// Primary Region Entry

export interface PrimaryRegionEntry {
  region: string;
  accountId: string;
  isPrimary: true;
  displayName: string;
  status: 'active';
}

/** Union type for the list endpoint which returns both primary and satellite entries. */
export type RegionEntry = PrimaryRegionEntry | SatelliteRecord;

// Health

export interface SatelliteHealth {
  satelliteId: string;
  region: string;
  accountId: string;
  status: SatelliteStatus;
  /**
   * Canonical band from the satellite's recorded status.
   *
   * Replaces a `health` object carrying `lambdaInvocation`,
   * `eventBridgeForwarding` and `s3Access` booleans. None of those probes was ever
   * run — all three were the `status` field restated, and a degraded satellite
   * reported EventBridge as the specific failure purely so the shape had one
   * `false` in it.
   */
  band: HealthBand;
  lifecycle: Lifecycle;
}

export interface AggregateHealth {
  totalActive: number;
  /** Worst-rank-wins across contributing satellites; `unknown` when none do. */
  band: HealthBand;
  counts: Record<HealthBand, number>;
  satellites: SatelliteHealth[];
}

// CRUD Inputs

export interface CreateSatelliteInput {
  region: string;
  accountId?: string;
  displayName?: string;
  description?: string;
}

export interface UpdateSatelliteInput {
  displayName?: string;
  description?: string;
}

// Filters

export interface RegionFilters {
  status?: SatelliteStatus;
  type?: SatelliteType;
  /** `platform`: the `PLATFORM` satellites AI Models locations attach to. */
  owner?: 'platform';
}
