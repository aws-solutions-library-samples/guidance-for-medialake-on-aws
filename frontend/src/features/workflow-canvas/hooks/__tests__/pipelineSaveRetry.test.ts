/**
 * Canvas pipeline saves retry once on 409 PIPE_022 — and on nothing else.
 *
 * Runs the real `useUpdatePipeline` hook against a QueryClient built with the
 * app's own defaults (`createQueryClient`), so the test also proves the save
 * options override the app-wide `retry: 1` for every error.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { ApiError } from '@/shared/api';
import { useUpdatePipeline } from '@/features/pipelines/api';
import { createQueryClient } from '@/lib/queryClient';
import {
  PIPELINE_CHANGED_CONCURRENTLY,
  pipelineSaveRetryOptions,
  retryPipelineSaveOnConflict,
} from '../pipelineSaveRetry';

function apiError(status: number, code: string): ApiError {
  return new ApiError({
    status,
    error: { code, message: code, correlationId: 'c-1', timestamp: '2026-10-04T00:00:00Z' },
  });
}

const saved = { data: { pipelineId: 'p-1', name: 'My Pipeline' } };

function renderSaveHook() {
  const client = createQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  return renderHook(() => useUpdatePipeline(pipelineSaveRetryOptions), { wrapper });
}

const update = { id: 'p-1', data: { name: 'My Pipeline' } };

describe('retryPipelineSaveOnConflict', () => {
  it('retries the first PIPE_022 conflict only', () => {
    const conflict = apiError(409, PIPELINE_CHANGED_CONCURRENTLY);
    expect(retryPipelineSaveOnConflict(0, conflict)).toBe(true);
    expect(retryPipelineSaveOnConflict(1, conflict)).toBe(false);
  });

  it.each([
    ['duplicate name', apiError(409, 'PIPE_003')],
    ['invalid name', apiError(400, 'PIPE_004')],
    ['forbidden', apiError(403, 'FORBIDDEN')],
    ['server error', apiError(500, 'INTERNAL_ERROR')],
    ['non-API error', new Error('boom')],
  ])('does not retry %s', (_label, error) => {
    expect(retryPipelineSaveOnConflict(0, error)).toBe(false);
  });
});

describe('canvas save through useUpdatePipeline', () => {
  const patch = vi.mocked(api.patch);

  beforeEach(() => {
    patch.mockReset();
  });

  it('succeeds without surfacing an error when the first attempt hits PIPE_022', async () => {
    patch.mockRejectedValueOnce(apiError(409, PIPELINE_CHANGED_CONCURRENTLY));
    patch.mockResolvedValueOnce(saved as never);
    const { result } = renderSaveHook();

    let response: unknown;
    await act(async () => {
      response = await result.current.mutateAsync(update);
    });

    expect(patch).toHaveBeenCalledTimes(2);
    expect(response).toMatchObject({ pipelineId: 'p-1' });
  });

  it('gives up after one retry when the conflict persists', async () => {
    patch.mockRejectedValue(apiError(409, PIPELINE_CHANGED_CONCURRENTLY));
    const { result } = renderSaveHook();

    await act(async () => {
      await expect(result.current.mutateAsync(update)).rejects.toMatchObject({
        code: PIPELINE_CHANGED_CONCURRENTLY,
      });
    });
    expect(patch).toHaveBeenCalledTimes(2);
  });

  it('does not retry a duplicate-name rejection (overrides the app-wide retry)', async () => {
    patch.mockRejectedValue(apiError(409, 'PIPE_003'));
    const { result } = renderSaveHook();

    await act(async () => {
      await expect(result.current.mutateAsync(update)).rejects.toMatchObject({
        code: 'PIPE_003',
      });
    });
    expect(patch).toHaveBeenCalledTimes(1);
  });
});
