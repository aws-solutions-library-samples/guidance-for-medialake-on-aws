/**
 * policyHooks — Unit Tests
 *
 * The policy is a per-tenant singleton, so the hooks make two decisions the
 * caller should not have to: reading through the list route so "not configured"
 * is `null` rather than a 404 error, and picking POST vs PATCH on save.
 */

import { renderHook, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const { mockGet, mockPost, mockPatch } = vi.hoisted(() => ({
  mockGet: vi.fn(),
  mockPost: vi.fn(),
  mockPatch: vi.fn(),
}));

vi.mock('@/shared/api', async (importActual) => {
  const actual = await importActual<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: mockGet, post: mockPost, patch: mockPatch, delete: vi.fn() },
  };
});

vi.mock('@/utils/logger');

import { useModelPolicy, useSaveModelPolicy } from '../api/policyHooks';

const POLICY = {
  tenantId: 't-1',
  mode: 'allowlist' as const,
  allowedModels: ['bedrock/*'],
  blockedModels: [],
  allowCustomModels: true,
  allowTrainingEligibleModels: false,
  allowGlobalCrossRegionInference: false,
  updatedBy: 'u-1',
  updatedAt: '2026-09-01T00:00:00.000Z',
};

const INPUT = {
  mode: 'allowlist' as const,
  allowedModels: ['bedrock/*'],
  blockedModels: [],
  allowCustomModels: true,
  allowTrainingEligibleModels: false,
  allowGlobalCrossRegionInference: false,
  requireNamedAlias: false,
  allowedLocations: [],
  allowedJurisdictions: [],
};

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { wrapper, queryClient };
}

describe('useModelPolicy', () => {
  beforeEach(() => vi.clearAllMocks());

  it('reads the singleton through the list route and returns the first item', async () => {
    mockGet.mockResolvedValue({ data: { items: [POLICY], pagination: { hasMore: false } } });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useModelPolicy(), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith('models/policies');
    expect(result.current.data).toEqual(POLICY);
  });

  it('returns null (not an error) when no policy is configured', async () => {
    mockGet.mockResolvedValue({ data: { items: [], pagination: { hasMore: false } } });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useModelPolicy(), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toBeNull();
  });
});

describe('useSaveModelPolicy', () => {
  beforeEach(() => vi.clearAllMocks());

  it('POSTs when no policy exists', async () => {
    mockPost.mockResolvedValue({ data: POLICY });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useSaveModelPolicy(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({ input: INPUT, exists: false });
    });

    expect(mockPost).toHaveBeenCalledWith('models/policies', INPUT);
    expect(mockPatch).not.toHaveBeenCalled();
  });

  it('PATCHes when a policy exists and primes the cached singleton', async () => {
    mockPatch.mockResolvedValue({ data: POLICY });
    const { wrapper, queryClient } = createWrapper();
    const { result } = renderHook(() => useSaveModelPolicy(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({ input: INPUT, exists: true });
    });

    expect(mockPatch).toHaveBeenCalledWith('models/policies/current', INPUT);
    expect(mockPost).not.toHaveBeenCalled();
    expect(queryClient.getQueryData(['ai-model-policies', 'current'])).toEqual(POLICY);
  });
});
