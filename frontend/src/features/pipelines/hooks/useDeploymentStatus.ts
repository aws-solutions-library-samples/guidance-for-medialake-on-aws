/**
 * useDeploymentStatus — Polls deployment status for a pipeline execution.
 *
 * Uses React Query with conditional refetchInterval to poll
 * `GET /pipelines/status/{executionArn}` until a terminal state is reached.
 */

import { useQuery } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { pipelineKeys } from '../api';
import type { PipelineStatus } from '../types';

// Types

interface DeploymentStatusResponse {
  deployment_stage: PipelineStatus;
  execution_status: string;
  error?: string;
}

export interface UseDeploymentStatusReturn {
  deploymentStage: PipelineStatus | null;
  executionStatus: string | null;
  isDeploying: boolean;
  error: string | null;
}

// Constants

const TERMINAL_STAGES: PipelineStatus[] = ['deployed', 'failed'];
const TERMINAL_EXECUTION_STATUSES = ['succeeded', 'failed', 'timed_out', 'aborted'];
const POLL_INTERVAL_MS = 3000;

// Hook

export function useDeploymentStatus(executionArn: string | null): UseDeploymentStatusReturn {
  const { data, error: queryError } = useQuery({
    queryKey: pipelineKeys.custom('deployment-status', executionArn ?? ''),
    queryFn: async () => {
      logger.debug('[useDeploymentStatus] Polling', { executionArn });
      const response = await api.get<ApiResponse<DeploymentStatusResponse>>(
        `pipelines/status/${encodeURIComponent(executionArn!)}`
      );
      return response.data;
    },
    enabled: !!executionArn,
    refetchInterval: (query) => {
      const stage = query.state.data?.deployment_stage;
      const execStatus = query.state.data?.execution_status;

      if (stage && TERMINAL_STAGES.includes(stage)) return false;
      if (execStatus && TERMINAL_EXECUTION_STATUSES.includes(execStatus)) return false;

      return POLL_INTERVAL_MS;
    },
  });

  if (queryError) {
    logger.error('[useDeploymentStatus] Poll error', { error: queryError });
  }

  const deploymentStage = data?.deployment_stage ?? null;
  const executionStatus = data?.execution_status ?? null;
  const isTerminal =
    (deploymentStage !== null && TERMINAL_STAGES.includes(deploymentStage)) ||
    (executionStatus !== null && TERMINAL_EXECUTION_STATUSES.includes(executionStatus));

  return {
    deploymentStage,
    executionStatus,
    isDeploying: !!executionArn && !isTerminal,
    error: data?.error ?? null,
  };
}
