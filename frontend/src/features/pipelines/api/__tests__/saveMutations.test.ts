/**
 * The pipeline save mutations: a save's result is
 * merged into the cached record and never replaces it, so `configuration.settings`
 * survives a save; the detail is invalidated and the lists reconciled.
 */

import { createElement, type ReactNode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { pipelineKeys, useCreatePipeline, useUpdatePipeline } from '../index';
import type { Pipeline } from '../../types';

const RECORD = {
  pipelineId: 'p-1',
  name: 'Old name',
  description: '',
  status: 'deployed',
  active: true,
  currentVersion: 3,
  deployedVersion: 3,
  configuration: { nodes: [], edges: [], settings: { retryAttempts: 4 } },
} as unknown as Pipeline;

const RESULT = {
  pipelineId: 'p-1',
  updatedFields: ['configuration'],
  status: 'deployed',
  currentVersion: 4,
  deployedVersion: 3,
};

function setup() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  client.setQueryData(pipelineKeys.detail('p-1'), RECORD);
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  return { client, wrapper, invalidate };
}

describe('useUpdatePipeline', () => {
  beforeEach(() => vi.mocked(api.patch).mockReset());

  it('returns the typed save result and keeps the cached record whole', async () => {
    const { client, wrapper, invalidate } = setup();
    vi.mocked(api.patch).mockResolvedValue({ data: RESULT } as never);
    const { result } = renderHook(() => useUpdatePipeline(), { wrapper });
    let saved: unknown;
    await act(async () => {
      saved = await result.current.mutateAsync({ id: 'p-1', data: { name: 'New name' } });
    });
    expect(saved).toEqual(RESULT);
    const cached = client.getQueryData<Pipeline>(pipelineKeys.detail('p-1'))!;
    expect(cached.configuration.settings).toEqual({ retryAttempts: 4 });
    expect(cached).toMatchObject({ name: 'New name', currentVersion: 4, deployedVersion: 3 });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: pipelineKeys.detail('p-1') });
  });

  it('shows a rename before the save settles', async () => {
    const { client, wrapper } = setup();
    let nameDuringSave: string | undefined;
    vi.mocked(api.patch).mockResolvedValue({ data: RESULT } as never);
    // The caller's onMutate runs after the optimistic patch, so it sees the rename.
    const { result } = renderHook(
      () =>
        useUpdatePipeline({
          onMutate: () => {
            nameDuringSave = client.getQueryData<Pipeline>(pipelineKeys.detail('p-1'))?.name;
          },
        }),
      { wrapper }
    );
    await act(async () => {
      await result.current.mutateAsync({ id: 'p-1', data: { name: 'Renamed' } });
    });
    expect(nameDuringSave).toBe('Renamed');
  });
});

// Its own block, without the mockReset above: a rejected mock set up after mockReset in
// the same block was reported by vitest as the test's own failure.
describe('useUpdatePipeline on failure', () => {
  it('restores the cached record when the save fails', async () => {
    const { client, wrapper } = setup();
    vi.mocked(api.patch).mockRejectedValue(new Error('nope'));
    const { result } = renderHook(() => useUpdatePipeline({ retry: false }), { wrapper });
    await act(async () => {
      await expect(
        result.current.mutateAsync({ id: 'p-1', data: { name: 'Renamed' } })
      ).rejects.toThrow('nope');
    });
    expect(client.getQueryData<Pipeline>(pipelineKeys.detail('p-1'))!.name).toBe('Old name');
  });
});

describe('useCreatePipeline', () => {
  beforeEach(() => vi.mocked(api.post).mockReset());

  it('does not write the save result as a record', async () => {
    const { client, wrapper } = setup();
    vi.mocked(api.post).mockResolvedValue({
      data: { ...RESULT, pipelineId: 'p-2', currentVersion: 1 },
    } as never);
    const { result } = renderHook(() => useCreatePipeline(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'New', configuration: { nodes: [], edges: [] } });
    });
    expect(client.getQueryData(pipelineKeys.detail('p-2'))).toBeUndefined();
  });
});
