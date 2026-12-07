import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args) },
}));

import { ApiError } from '@/shared/api';
import { useNamespaceFieldLabels, useNamespaceGovernance } from '../namespace-catalog';

// One client per test, not per render: a fresh client on every render restarts the query.
let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

describe('useNamespaceFieldLabels', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  it("maps each field key to its block major's declared display name and unit", async () => {
    get.mockResolvedValue({
      data: {
        fields: [
          { fieldId: 'fld-a', name: 'triangleCount' },
          { fieldId: 'fld-b', name: 'boundsX' },
          { fieldId: 'fld-c', name: 'undeclared' },
        ],
        fieldSnapshot: [
          { fieldId: 'fld-a', displayName: 'Triangles', unit: null },
          { fieldId: 'fld-b', displayName: 'Width (X)', unit: 'm' },
          { fieldId: 'fld-c', displayName: '  ' },
        ],
      },
    });
    const entry = {
      namespace: 'technical.model',
      displayName: 'x',
      blockId: 'blk-1',
      latestMajor: 2,
    };
    const { result } = renderHook(() => useNamespaceFieldLabels(entry), { wrapper });
    await waitFor(() => expect(result.current.size).toBe(2));
    expect(get).toHaveBeenCalledWith('schemas/blocks/blk-1/versions/2');
    expect(result.current.get('triangleCount')).toEqual({
      displayName: 'Triangles',
      unit: undefined,
    });
    expect(result.current.get('boundsX')).toEqual({ displayName: 'Width (X)', unit: 'm' });
    // A blank display name is no label: the card falls back to the machine key.
    expect(result.current.has('undeclared')).toBe(false);
  });

  it('asks for nothing and returns no labels for an ad-hoc namespace', () => {
    const { result } = renderHook(
      () => useNamespaceFieldLabels({ namespace: 'shoot', displayName: 'shoot' }),
      { wrapper }
    );
    expect(result.current.size).toBe(0);
    expect(get).not.toHaveBeenCalled();
  });

  it('degrades to no labels when the read fails', async () => {
    get.mockImplementation(() => Promise.reject(new Error('403')));
    const entry = {
      namespace: 'technical.model',
      displayName: 'x',
      blockId: 'blk-1',
      latestMajor: 1,
    };
    const { result } = renderHook(() => useNamespaceFieldLabels(entry), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(result.current.size).toBe(0);
  });

  it('preserves gated governance for explicit segment save intent', async () => {
    get.mockResolvedValue({ data: { promotionPolicy: { writeMode: 'gated' } } });
    const { result } = renderHook(() => useNamespaceGovernance('speech.diarization'), { wrapper });

    await waitFor(() => expect(result.current.data).toEqual({ writeMode: 'gated' }));
  });

  it('treats a missing optional namespace config as a quiet direct-mode fallback', async () => {
    get.mockRejectedValue(
      new ApiError({
        status: 404,
        error: {
          code: 'NOT_FOUND',
          message: 'Not found',
          correlationId: 'c',
          timestamp: 't',
        },
      })
    );
    const { result } = renderHook(() => useNamespaceGovernance('speech.diarization'), { wrapper });

    await waitFor(() => expect(result.current.data).toEqual({ writeMode: 'direct' }));
    expect(get).toHaveBeenCalledWith('schemas/blocks/by-namespace/speech.diarization/config', {
      suppressGlobalError: true,
    });
    expect(result.current.isError).toBe(false);
  });
});
