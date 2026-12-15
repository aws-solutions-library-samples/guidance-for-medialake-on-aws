/**
 * Integration Types
 *
 * Core types for the Integration Service — centralized credential management
 * for all external service connections across the Media Lake platform.
 */

import type { BaseEntity } from '@/shared/api/types';
import type { HealthBand } from '@/shared/types/health';

// Enums (as union types)

/**
 * Type of external service integration.
 */
export type IntegrationType =
  | 'inference_provider'
  | 'search_provider'
  | 'storage_connector'
  | 'pipeline_node'
  | 'secure_value'
  | 'notification_channel'
  | 'custom';

/**
 * Authentication method used by the integration.
 */
export type AuthMethod =
  | 'basic_auth'
  | 'api_key'
  | 'opaque'
  | 'oauth2_client_credentials'
  | 'oauth2_authorization_code'
  | 'aws_iam_role';

/**
 * Lifecycle status of an integration.
 */
export type IntegrationStatus =
  'pending' | 'active' | 'inactive' | 'expired' | 'rotating' | 'failed' | 'revoked' | 'deleted';

/**
 * Health level computed from credential access audit data — the canonical band.
 *
 * Aliased rather than re-declared: the previous local union was value-identical
 * apart from spelling `error` as `unhealthy`, which was enough to stop an
 * integration's health being compared with anything else on the platform.
 */
export type HealthStatusLevel = HealthBand;

// Core Entity

/**
 * Integration record representing an external service connection.
 * Credential values are always masked in API responses.
 */
export interface Integration extends BaseEntity {
  integrationId: string;
  name: string;
  displayName: string;
  description?: string;
  type: IntegrationType;
  provider?: string;
  authMethod: AuthMethod;
  credentials: Record<string, string>;
  secretArn: string;
  secretVersion: string;
  tags: string[];
  /** Pipeline node types allowed to bind it (empty: no node-type rule). */
  nodeTypes?: string[];
  /** Hosts the credential may be sent to, `*.domain` allowed (empty: no host rule). */
  allowedHosts?: string[];
  status: IntegrationStatus;
  health: {
    status: HealthStatusLevel;
    lastCheckedAt?: string;
    lastSuccessfulUseAt?: string;
    errorRate24h?: number;
  };
  rotationConfig?: {
    enabled: boolean;
    intervalDays: number;
    lastRotatedAt?: string;
    nextRotationAt?: string;
    reminderDaysBefore: number[];
  };
  oauthConfig?: {
    clientId: string;
    authorizationUrl?: string;
    tokenUrl: string;
    redirectUri?: string;
    scopes: string[];
    audience?: string;
  };
  oauthState?: {
    tokenExpiresAt: string;
    tokenRefreshedAt?: string;
    /**
     * `authorized`: signed in. `lost`: the provider refused the refresh token for
     * good, so the user must sign in again. Absent: nobody has signed in yet.
     */
    authorizationStatus: 'pending' | 'authorized' | 'lost' | 'expired' | 'revoked';
    /** Set when authorization was lost. */
    lostAt?: string;
    connectedAt?: string;
    /** The provider account that signed in (non-secret). */
    account?: { id: string; login: string };
  };
  owner: string;
  createdBy: string;
  version: number;
}

// Input Types

/**
 * Input for creating a new integration.
 *
 * `displayName` is the only label the UI collects. `name` — the stable key the
 * service resolves credentials by — is derived server-side from it (slugged and
 * suffixed until unique within the tenant). It stays optional here for callers
 * that already hold a key, such as scripted setup.
 */
export interface CreateIntegrationInput {
  displayName: string;
  name?: string;
  description?: string;
  type: IntegrationType;
  provider?: string;
  authMethod: AuthMethod;
  credentials: Record<string, string>;
  tags?: string[];
  nodeTypes?: string[];
  allowedHosts?: string[];
  rotationConfig?: {
    enabled: boolean;
    intervalDays: number;
    reminderDaysBefore?: number[];
  };
}

/**
 * Input for updating an existing integration.
 * Requires `version` for optimistic concurrency control.
 */
export interface UpdateIntegrationInput {
  displayName?: string;
  description?: string;
  tags?: string[];
  nodeTypes?: string[];
  allowedHosts?: string[];
  credentials?: Record<string, string>;
  rotationConfig?: {
    enabled: boolean;
    intervalDays: number;
    reminderDaysBefore?: number[];
  };
  version: number;
}

// Action Result Types

/**
 * Result of a connection test against an integration's external service.
 */
export type ConnectionCheckStatus = 'passed' | 'failed' | 'skipped';

/** One check a connection probe made, in the order it ran. */
export interface ConnectionCheck {
  name: string;
  status: ConnectionCheckStatus;
}

/** Non-secret facts a probe learned; each present only when learned. */
export interface ConnectionTestFacts {
  endpointHost?: string;
  tokenHost?: string;
  grantedScopes?: string[];
  serviceApiVersion?: string;
}

export interface ConnectionTestResult {
  status: 'success' | 'failure';
  latencyMs: number;
  message: string;
  testedAt: string;
  /** The provider probe that ran (`default`, `tams`, …). */
  probe?: string;
  /** `OK`, or the closed reason code for a failure. */
  reason?: string;
  checks?: ConnectionCheck[];
  facts?: ConnectionTestFacts;
}

/**
 * Result of a credential rotation operation.
 */
export interface RotationResult {
  integrationId: string;
  secretVersion: string;
  rotatedAt: string;
  nextRotationAt?: string;
  versionStage: string;
}

// Filter Types

/**
 * Filters for querying integrations.
 */
export interface IntegrationFilters {
  type?: IntegrationType;
  status?: IntegrationStatus;
}
