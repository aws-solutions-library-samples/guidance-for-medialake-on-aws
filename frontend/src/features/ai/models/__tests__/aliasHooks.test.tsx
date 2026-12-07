/**
 * aliasHooks — Unit Tests
 *
 * Verifies useSelectable calls the alias-native `/models/selectable` endpoint
 * with the capability filter and unwraps the `data.items` envelope.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const { mockGet } = vi.hoisted(() => ({ mockGet: vi.fn() }));

vi.mock('@/shared/api', async (importActual) => {
  const actual = await importActual<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: mockGet, post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  };
});

vi.mock('@/utils/logger');

import { useSelectable } from '../api/aliasHooks';

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

describe('useSelectable', () => {
  beforeEach(() => vi.clearAllMocks());

  it('fetches capability-filtered selectable models and unwraps data.items', async () => {
    mockGet.mockResolvedValue({
      data: {
        items: [
          {
            kind: 'providerModel',
            providerId: 'bedrock',
            providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
            displayName: 'Claude 3 Haiku',
            region: 'us-east-1',
            status: 'active',
            capabilities: ['chat'],
          },
        ],
      },
    });

    const { result } = renderHook(() => useSelectable('chat'), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith('models/selectable?capability=chat');
    expect(result.current.data).toHaveLength(1);
    expect(result.current.data?.[0]?.kind).toBe('providerModel');
  });

  it('omits the capability query param when none is provided', async () => {
    mockGet.mockResolvedValue({ data: { items: [] } });

    const { result } = renderHook(() => useSelectable(), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith('models/selectable');
  });
});
