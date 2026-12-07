/**
 * Deployment Slice — Zustand store for per-pipeline deployment state.
 *
 * Tracks deployment status, sub-stage progression, version token for optimistic
 * locking, last deployment error, last test execution ARN, and the deployed
 * resource manifest (hashes) for redeploy-needed detection.
 *
 * All state is keyed by `pipelineId` so multiple pipelines can be tracked
 * simultaneously (e.g., background polling for a list view).
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';

// Types

/** All deployment status values returned by the backend. */
export type DeploymentStatusValue =
  | 'DRAFT'
  | 'INITIALIZING'
  | 'PROVISIONING'
  | 'CREATING_RESOURCES'
  | 'PROCESSING_NODES'
  | 'BUILDING_ASL'
  | 'CREATING_STATE_MACHINE'
  | 'CREATING_EVENT_RULES'
  | 'FINALIZING'
  | 'DEPLOYED'
  | 'FAILED'
  | 'DELETING'
  | 'DELETED';

/** Provisioning sub-stages reported while status=PROVISIONING. */
export type DeploymentSubStage =
  | 'CREATING_RESOURCES'
  | 'PROCESSING_NODES'
  | 'BUILDING_ASL'
  | 'CREATING_STATE_MACHINE'
  | 'CREATING_EVENT_RULES'
  | 'FINALIZING';

export interface DeploymentError {
  code: string;
  stage: string;
  message: string;
}

export interface ResourceManifestHashes {
  graph_hash: string;
  config_hash: string;
  sfn_definition_hash: string;
  pattern_hash: string;
}

export interface PipelineDeploymentState {
  status: DeploymentStatusValue;
  subStage: DeploymentSubStage | null;
  versionToken: string | null;
  lastError: DeploymentError | null;
  lastTestExecutionArn: string | null;
  /** Execution ID of the last test run — drives the live timeline overlay. */
  lastTestExecutionId: string | null;
  resourceManifest: ResourceManifestHashes | null;
  /**
   * Authoritative "saved config differs from deployed" flag, computed
   * server-side (`GET /pipelines/{id}` → `has_changes`). Drives the
   * RedeployBanner — the client can't reproduce the SHA-256 manifest hashes.
   */
  hasChanges: boolean;
}

export const DEFAULT_DEPLOYMENT_STATE: PipelineDeploymentState = {
  status: 'DRAFT',
  subStage: null,
  versionToken: null,
  lastError: null,
  lastTestExecutionArn: null,
  lastTestExecutionId: null,
  resourceManifest: null,
  hasChanges: false,
};

/**
 * Normalize a backend deployment status to the canonical uppercase
 * {@link DeploymentStatusValue}.
 *
 * The backend serializes its `DeploymentStatus` StrEnum as lowercase
 * (`"deployed"`, `"provisioning"`, …), but the frontend vocabulary — badge
 * variants, in-flight/terminal sets, version metadata — is uppercase. Without
 * this coercion a deployed pipeline reads as an unknown status: the badge falls
 * back to "Draft" and `isTerminalStatus`/`isInFlightStatus` never match, so the
 * deployment poller loops forever. Unknown values fall back to `DRAFT`.
 */
export function normalizeDeploymentStatus(
  status: string | null | undefined
): DeploymentStatusValue {
  if (!status) return 'DRAFT';
  return status.toUpperCase() as DeploymentStatusValue;
}

interface DeploymentSliceState {
  /** Deployment state per pipeline ID. */
  pipelines: Record<string, PipelineDeploymentState>;
}

interface DeploymentSliceActions {
  setDeploymentStatus: (
    pipelineId: string,
    status: DeploymentStatusValue,
    subStage?: DeploymentSubStage | null
  ) => void;
  setVersionToken: (pipelineId: string, token: string | null) => void;
  setLastError: (pipelineId: string, error: DeploymentError | null) => void;
  setTestExecutionArn: (pipelineId: string, arn: string | null) => void;
  setTestExecutionId: (pipelineId: string, executionId: string | null) => void;
  setResourceManifest: (pipelineId: string, manifest: ResourceManifestHashes | null) => void;
  setHasChanges: (pipelineId: string, hasChanges: boolean) => void;
  clearDeploymentState: (pipelineId: string) => void;
}

type DeploymentSliceStore = DeploymentSliceState & { actions: DeploymentSliceActions };

// Helpers

/** Return current state for a pipeline or the default if unknown. */
function getOrDefault(
  pipelines: Record<string, PipelineDeploymentState>,
  pipelineId: string
): PipelineDeploymentState {
  return pipelines[pipelineId] ?? { ...DEFAULT_DEPLOYMENT_STATE };
}

/** Mutation helper that produces a new pipelines map with one entry merged. */
function updatePipeline(
  pipelines: Record<string, PipelineDeploymentState>,
  pipelineId: string,
  patch: Partial<PipelineDeploymentState>
): Record<string, PipelineDeploymentState> {
  const current = getOrDefault(pipelines, pipelineId);
  return {
    ...pipelines,
    [pipelineId]: { ...current, ...patch },
  };
}

// Internal store (not exported directly)

const useDeploymentStoreInternal = create<DeploymentSliceStore>()(
  subscribeWithSelector((set) => ({
    pipelines: {},

    actions: {
      setDeploymentStatus: (pipelineId, status, subStage = null) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, { status, subStage }),
        }));
      },

      setVersionToken: (pipelineId, token) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, { versionToken: token }),
        }));
      },

      setLastError: (pipelineId, error) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, { lastError: error }),
        }));
      },

      setTestExecutionArn: (pipelineId, arn) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, { lastTestExecutionArn: arn }),
        }));
      },

      setTestExecutionId: (pipelineId, executionId) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, {
            lastTestExecutionId: executionId,
          }),
        }));
      },

      setResourceManifest: (pipelineId, manifest) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, { resourceManifest: manifest }),
        }));
      },

      setHasChanges: (pipelineId, hasChanges) => {
        set((state) => ({
          pipelines: updatePipeline(state.pipelines, pipelineId, { hasChanges }),
        }));
      },

      clearDeploymentState: (pipelineId) => {
        set((state) => {
          if (!(pipelineId in state.pipelines)) return state;
          const next = { ...state.pipelines };
          delete next[pipelineId];
          return { pipelines: next };
        });
      },
    },
  }))
);

// Public API — Atomic Selectors

/** Current deployment status for a pipeline (defaults to DRAFT if unknown). */
export const useDeploymentStatus = (pipelineId: string): DeploymentStatusValue =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).status
  );

/** Current provisioning sub-stage for a pipeline. */
export const useDeploymentSubStage = (pipelineId: string): DeploymentSubStage | null =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).subStage
  );

/** Last deployment error for a pipeline (null when no error). */
export const useDeploymentError = (pipelineId: string): DeploymentError | null =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).lastError
  );

/** ARN of the last test execution launched for the pipeline. */
export const useTestExecutionArn = (pipelineId: string): string | null =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).lastTestExecutionArn
  );

/** Execution ID of the last test run (drives the live canvas overlay). */
export const useTestExecutionId = (pipelineId: string): string | null =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).lastTestExecutionId
  );

/** Hash manifest of the last successful deployment, or null. */
export const useResourceManifest = (pipelineId: string): ResourceManifestHashes | null =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).resourceManifest
  );

/** Optimistic-lock version token for the pipeline. */
export const useDeploymentVersionToken = (pipelineId: string): string | null =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).versionToken
  );

/** Authoritative "saved config differs from deployed" flag (server-computed). */
export const useHasChanges = (pipelineId: string): boolean =>
  useDeploymentStoreInternal(
    (state) => (state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE).hasChanges
  );

/** Full deployment state snapshot for a single pipeline. */
export const usePipelineDeploymentState = (pipelineId: string): PipelineDeploymentState =>
  useDeploymentStoreInternal((state) => state.pipelines[pipelineId] ?? DEFAULT_DEPLOYMENT_STATE);

/** Single, stable reference to all deployment actions. */
export const useDeploymentActions = (): DeploymentSliceActions =>
  useDeploymentStoreInternal((state) => state.actions);

// Test-only helpers

/**
 * Test-only: reset the entire deployment slice to initial state.
 *
 * Not exported from the module barrel — import directly from this file in tests.
 */
export const __resetDeploymentStore = (): void => {
  useDeploymentStoreInternal.setState({ pipelines: {} });
};

/**
 * Test-only: read current state snapshot without reactive subscription.
 */
export const __getDeploymentStoreSnapshot = (): DeploymentSliceState => {
  const { pipelines } = useDeploymentStoreInternal.getState();
  return { pipelines };
};
