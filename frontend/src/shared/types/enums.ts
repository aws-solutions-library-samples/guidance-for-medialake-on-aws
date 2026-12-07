/**
 * Shared TypeScript enum constants — single source of truth for cross-feature enums.
 *
 * Values are lowercase snake_case matching the backend `backend/src/shared/enums.py`.
 * Exported as const objects (not TS enums) for better tree-shaking and type inference.
 */

// Asset Status

export const AssetStatus = {
  DRAFT: 'draft',
  UPLOADING: 'uploading',
  PROCESSING: 'processing',
  ACTIVE: 'active',
  PUBLISHED: 'published',
  IN_REVIEW: 'in_review',
  APPROVED: 'approved',
  QUARANTINED: 'quarantined',
  ARCHIVED: 'archived',
  DELETED: 'deleted',
  ERROR: 'error',
} as const;

export type AssetStatusType = (typeof AssetStatus)[keyof typeof AssetStatus];

// Pipeline Deployment Status

export const PipelineDeploymentStatus = {
  DRAFT: 'draft',
  INITIALIZING: 'initializing',
  VALIDATING: 'validating',
  CREATING_RESOURCES: 'creating_resources',
  PROCESSING_NODES: 'processing_nodes',
  BUILDING_ASL: 'building_asl',
  CREATING_STATE_MACHINE: 'creating_state_machine',
  CREATING_EVENT_RULES: 'creating_event_rules',
  FINALIZING: 'finalizing',
  DEPLOYED: 'deployed',
  FAILED: 'failed',
  DELETING: 'deleting',
  PAUSED: 'paused',
} as const;

export type PipelineDeploymentStatusType =
  (typeof PipelineDeploymentStatus)[keyof typeof PipelineDeploymentStatus];

// Pipeline Execution Status

export const PipelineExecutionStatus = {
  RUNNING: 'running',
  SUCCEEDED: 'succeeded',
  FAILED: 'failed',
  TIMED_OUT: 'timed_out',
  ABORTED: 'aborted',
  CACHED: 'cached',
} as const;

export type PipelineExecutionStatusType =
  (typeof PipelineExecutionStatus)[keyof typeof PipelineExecutionStatus];
