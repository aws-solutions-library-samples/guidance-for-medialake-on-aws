/**
 * useDeploymentPolling — Polls pipeline deployment status and syncs into Zustand.
 *
 * Fetches `GET pipelines/{id}` every 2 seconds while the status is an in-flight
 * state (INITIALIZING, PROVISIONING, CREATING_RESOURCES, PROCESSING_NODES,
 * BUILDING_ASL, CREATING_STATE_MACHINE, CREATING_EVENT_RULES, FINALIZING,
 * DELETING) and stops polling immediately when the status becomes terminal
 * (DEPLOYED, FAILED, DRAFT, DELETED).
 *
 * Response fields are synced into the deployment slice so UI components can
 * subscribe via atomic selectors without re-fetching.
 */

import { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useDeploymentActions, normalizeDeploymentStatus } from '../store';
import type {
  DeploymentError,
  DeploymentStatusValue,
  DeploymentSubStage,
  ResourceManifestHashes,
} from '../store';

// Types

/** Subset of the `GET pipelines/{id}` response the hook consumes.
 *
 * The backend serializes responses in camelCase (`json_response` →
 * `to_camel_case_dict`), so these fields are camelCase on the wire. An earlier
 * snake_case shape here meant every optional field (`subStage`, `versionToken`,
 * `resourceManifest`, `deploymentError`) silently read as `undefined` — which
 * is why the resource manifest never populated and the RedeployBanner never
 * fired. `pipelineId` is the record's id field (there is no bare `id`).
 */
export interface PipelineDeploymentDetail {
  pipelineId?: string;
  status: DeploymentStatusValue;
  subStage?: DeploymentSubStage | null;
  currentStage?: DeploymentSubStage | null;
  versionToken?: string | null;
  deploymentError?: DeploymentError | null;
  resourceManifest?: ResourceManifestHashes | null;
  /** Authoritative "saved config differs from deployed" flag (server-computed). */
  hasChanges?: boolean;
  resourceSummary?: {
    sfnArn: string;
    lambdaCount: number;
    triggerCount: number;
  } | null;
}

export interface UseDeploymentPollingOptions {
  /** Disable polling (defaults to true when `pipelineId` is truthy). */
  enabled?: boolean;
}

// Constants

const POLL_INTERVAL_MS = 2_000;

const TERMINAL_STATUSES: ReadonlySet<DeploymentStatusValue> = new Set<DeploymentStatusValue>([
  'DEPLOYED',
  'FAILED',
  'DRAFT',
  'DELETED',
]);

const IN_FLIGHT_STATUSES: ReadonlySet<DeploymentStatusValue> = new Set<DeploymentStatusValue>([
  'INITIALIZING',
  'PROVISIONING',
  'CREATING_RESOURCES',
  'PROCESSING_NODES',
  'BUILDING_ASL',
  'CREATING_STATE_MACHINE',
  'CREATING_EVENT_RULES',
  'FINALIZING',
  'DELETING',
]);

/** Deployment query keys for cache coordination. */
export const deploymentPollingKeys = {
  all: ['pipelines'] as const,
  detail: (pipelineId: string) => ['pipelines', 'detail', pipelineId, 'deployment-status'] as const,
} as const;

// Helpers (pure, exported for testing)

export function isTerminalStatus(status: DeploymentStatusValue | undefined): boolean {
  return !!status && TERMINAL_STATUSES.has(status);
}

export function isInFlightStatus(status: DeploymentStatusValue | undefined): boolean {
  return !!status && IN_FLIGHT_STATUSES.has(status);
}

/**
 * Compute the React Query `refetchInterval` based on status.
 *
 * Returns `false` (disabled) on terminal states and `POLL_INTERVAL_MS`
 * on in-flight states. Unknown / undefined states default to the poll
 * interval (so a freshly-mounted hook will do an initial fetch).
 */
export function computeRefetchInterval(data: PipelineDeploymentDetail | undefined): number | false {
  if (!data) return POLL_INTERVAL_MS;
  return isTerminalStatus(data.status) ? false : POLL_INTERVAL_MS;
}

// Hook

/**
 * Poll deployment status for a pipeline, syncing the response into the
 * deployment slice so UI components can subscribe to atomic selectors.
 *
 * @param pipelineId - Pipeline ID to poll. Pass an empty string to disable.
 * @param options   - Optional flags. `enabled` defaults to `true`.
 */
export function useDeploymentPolling(
  pipelineId: string,
  options: UseDeploymentPollingOptions = {}
) {
  const { enabled = true } = options;
  const actions = useDeploymentActions();
  const queryEnabled = enabled && !!pipelineId;

  const query = useQuery({
    queryKey: deploymentPollingKeys.detail(pipelineId),
    enabled: queryEnabled,
    refetchInterval: (q) =>
      computeRefetchInterval(q.state.data as PipelineDeploymentDetail | undefined),
    refetchIntervalInBackground: false,
    staleTime: 0,
    queryFn: async (): Promise<PipelineDeploymentDetail> => {
      logger.debug('[useDeploymentPolling] Fetching', { pipelineId });
      const response = await api.get<ApiResponse<PipelineDeploymentDetail>>(
        `pipelines/${pipelineId}`
      );
      // Backend serializes status lowercase (e.g. "deployed"); the frontend
      // vocabulary is uppercase. Normalize here so the refetch-interval
      // terminal check and every downstream consumer see the canonical value —
      // otherwise a deployed pipeline never satisfies isTerminalStatus and the
      // poller loops forever.
      return {
        ...response.data,
        status: normalizeDeploymentStatus(response.data.status),
      };
    },
  });

  // Sync the latest successful response into Zustand so UI can use atomic
  // selectors without subscribing to the query cache directly.
  useEffect(() => {
    const data = query.data;
    if (!data) return;

    actions.setDeploymentStatus(
      pipelineId,
      data.status,
      data.subStage ?? data.currentStage ?? null
    );

    if (data.versionToken !== undefined) {
      actions.setVersionToken(pipelineId, data.versionToken ?? null);
    }

    if (data.status === 'FAILED') {
      actions.setLastError(pipelineId, data.deploymentError ?? null);
    } else {
      actions.setLastError(pipelineId, null);
    }

    if (data.resourceManifest !== undefined) {
      actions.setResourceManifest(pipelineId, data.resourceManifest ?? null);
    }

    // Authoritative redeploy signal from the server (drives the RedeployBanner).
    actions.setHasChanges(pipelineId, data.hasChanges ?? false);
  }, [pipelineId, query.data, actions]);

  return query;
}
