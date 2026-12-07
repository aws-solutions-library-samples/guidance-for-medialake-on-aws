/**
 * useDeploymentPolling — Unit Tests
 *
 * Mocks `api.get` and asserts:
 *  - Polls while the status is in-flight
 *  - Stops polling on terminal states (DEPLOYED, FAILED, DRAFT, DELETED)
 *  - Syncs status, sub-stage, error, and manifest into Zustand
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import {
  computeRefetchInterval,
  isTerminalStatus,
  isInFlightStatus,
  useDeploymentPolling,
  type PipelineDeploymentDetail,
} from '../hooks/useDeploymentPolling';
import { __resetDeploymentStore, __getDeploymentStoreSnapshot } from '../store/deploymentSlice';

// Mocks

const mockApiGet = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    get: (...args: unknown[]) => mockApiGet(...args),
  },
}));

function createClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function makeWrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}> {children} </QueryClientProvider>
  );
}

// Helpers tests

describe('useDeploymentPolling helpers', () => {
  it('isTerminalStatus flags DEPLOYED, FAILED, DRAFT, DELETED', () => {
    expect(isTerminalStatus('DEPLOYED')).toBe(true);
    expect(isTerminalStatus('FAILED')).toBe(true);
    expect(isTerminalStatus('DRAFT')).toBe(true);
    expect(isTerminalStatus('DELETED')).toBe(true);
    expect(isTerminalStatus('PROVISIONING')).toBe(false);
    expect(isTerminalStatus('INITIALIZING')).toBe(false);
    expect(isTerminalStatus('BUILDING_ASL')).toBe(false);
    expect(isTerminalStatus(undefined)).toBe(false);
  });

  it('isInFlightStatus flags all provisioning sub-stages and DELETING', () => {
    const inFlight = [
      'INITIALIZING',
      'PROVISIONING',
      'CREATING_RESOURCES',
      'PROCESSING_NODES',
      'BUILDING_ASL',
      'CREATING_STATE_MACHINE',
      'CREATING_EVENT_RULES',
      'FINALIZING',
      'DELETING',
    ] as const;
    for (const s of inFlight) {
      expect(isInFlightStatus(s)).toBe(true);
    }
    expect(isInFlightStatus('DEPLOYED')).toBe(false);
    expect(isInFlightStatus('FAILED')).toBe(false);
  });

  it('computeRefetchInterval returns false on terminal status and 2000ms otherwise', () => {
    expect(
      computeRefetchInterval({ id: 'p', status: 'DEPLOYED' } as PipelineDeploymentDetail)
    ).toBe(false);
    expect(computeRefetchInterval({ id: 'p', status: 'FAILED' } as PipelineDeploymentDetail)).toBe(
      false
    );
    expect(
      computeRefetchInterval({ id: 'p', status: 'PROVISIONING' } as PipelineDeploymentDetail)
    ).toBe(2000);
    expect(computeRefetchInterval(undefined)).toBe(2000);
  });
});

// Hook integration tests

describe('useDeploymentPolling hook', () => {
  beforeEach(() => {
    mockApiGet.mockReset();
    __resetDeploymentStore();
  });

  it('fetches deployment status and syncs status + sub-stage into Zustand', async () => {
    // Backend responses are camelCase (json_response → to_camel_case_dict).
    mockApiGet.mockResolvedValue({
      data: {
        pipelineId: 'pipe-1',
        status: 'PROVISIONING',
        subStage: 'BUILDING_ASL',
        versionToken: 'v-1',
      },
    });

    const client = createClient();
    renderHook(() => useDeploymentPolling('pipe-1'), { wrapper: makeWrapper(client) });

    await waitFor(() => {
      const state = __getDeploymentStoreSnapshot().pipelines['pipe-1'];
      expect(state?.status).toBe('PROVISIONING');
      expect(state?.subStage).toBe('BUILDING_ASL');
      expect(state?.versionToken).toBe('v-1');
    });

    expect(mockApiGet).toHaveBeenCalledWith('pipelines/pipe-1');
  });

  it('records deployment_error when status is FAILED', async () => {
    mockApiGet.mockResolvedValue({
      data: {
        pipelineId: 'pipe-1',
        status: 'FAILED',
        deploymentError: { code: 'PIPE_TIMEOUT', stage: 'PROVISIONING', message: 'boom' },
      },
    });

    const client = createClient();
    renderHook(() => useDeploymentPolling('pipe-1'), { wrapper: makeWrapper(client) });

    await waitFor(() => {
      const state = __getDeploymentStoreSnapshot().pipelines['pipe-1'];
      expect(state?.status).toBe('FAILED');
      expect(state?.lastError).toEqual({
        code: 'PIPE_TIMEOUT',
        stage: 'PROVISIONING',
        message: 'boom',
      });
    });
  });

  it('clears lastError when status is not FAILED', async () => {
    mockApiGet.mockResolvedValue({
      data: { id: 'pipe-1', status: 'DEPLOYED' },
    });

    const client = createClient();
    renderHook(() => useDeploymentPolling('pipe-1'), { wrapper: makeWrapper(client) });

    await waitFor(() => {
      const state = __getDeploymentStoreSnapshot().pipelines['pipe-1'];
      expect(state?.status).toBe('DEPLOYED');
      expect(state?.lastError).toBeNull();
    });
  });

  it('syncs resource_manifest hashes when present', async () => {
    mockApiGet.mockResolvedValue({
      data: {
        pipelineId: 'pipe-1',
        status: 'DEPLOYED',
        resourceManifest: {
          graph_hash: 'g1',
          config_hash: 'c1',
          sfn_definition_hash: 's1',
          pattern_hash: 'p1',
        },
      },
    });

    const client = createClient();
    renderHook(() => useDeploymentPolling('pipe-1'), { wrapper: makeWrapper(client) });

    await waitFor(() => {
      const state = __getDeploymentStoreSnapshot().pipelines['pipe-1'];
      expect(state?.resourceManifest).toEqual({
        graph_hash: 'g1',
        config_hash: 'c1',
        sfn_definition_hash: 's1',
        pattern_hash: 'p1',
      });
    });
  });

  it('does not fetch when enabled=false', async () => {
    mockApiGet.mockResolvedValue({
      data: { id: 'pipe-1', status: 'DEPLOYED' },
    });

    const client = createClient();
    renderHook(() => useDeploymentPolling('pipe-1', { enabled: false }), {
      wrapper: makeWrapper(client),
    });

    // Allow any microtask to flush
    await new Promise((r) => setTimeout(r, 20));
    expect(mockApiGet).not.toHaveBeenCalled();
  });

  it('does not fetch when pipelineId is empty', async () => {
    mockApiGet.mockResolvedValue({
      data: { id: '', status: 'DRAFT' },
    });

    const client = createClient();
    renderHook(() => useDeploymentPolling(''), { wrapper: makeWrapper(client) });

    await new Promise((r) => setTimeout(r, 20));
    expect(mockApiGet).not.toHaveBeenCalled();
  });
});
