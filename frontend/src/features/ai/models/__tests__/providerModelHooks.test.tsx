/**
 * providerHooks (model catalog) — Unit Tests
 *
 * Verifies useProviderModelsInfinite serializes server-side search / filter /
 * sort / pagination params, targets the global vs provider-scoped endpoint,
 * follows cursors, and that useTestModel posts to `models/test` and unwraps
 * the data envelope.
 */

import { renderHook, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const { mockGet, mockPost } = vi.hoisted(() => ({ mockGet: vi.fn(), mockPost: vi.fn() }));

vi.mock('@/shared/api', async (importActual) => {
  const actual = await importActual<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: mockGet, post: mockPost, patch: vi.fn(), delete: vi.fn() },
  };
});

vi.mock('@/utils/logger');

import { useProviderModelsInfinite, useTestModel } from '../api/providerHooks';

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function makePage(items: unknown[], nextCursor: string | null = null) {
  return {
    data: {
      items,
      pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: 25 },
    },
  };
}

describe('useProviderModelsInfinite', () => {
  beforeEach(() => vi.clearAllMocks());

  it('hits the global catalog endpoint with server-side params', async () => {
    mockGet.mockResolvedValue(makePage([]));

    const { result } = renderHook(
      () =>
        useProviderModelsInfinite(
          {
            q: 'claude',
            providerId: 'bedrock',
            status: 'active',
            inputModality: 'image',
            capability: 'chat',
            access: 'request_access',
            sortBy: 'name',
            sortOrder: 'desc',
          },
          { pageSize: 10 }
        ),
      { wrapper: createWrapper() }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const url = mockGet.mock.calls[0][0] as string;
    expect(url).toContain('models/provider-models?');
    const params = new URLSearchParams(url.split('?')[1]);
    expect(params.get('q')).toBe('claude');
    expect(params.get('provider_id')).toBe('bedrock');
    expect(params.get('status')).toBe('active');
    expect(params.get('input_modality')).toBe('image');
    expect(params.get('capability')).toBe('chat');
    expect(params.get('access')).toBe('request_access');
    expect(params.get('sort_by')).toBe('name');
    expect(params.get('sort_order')).toBe('desc');
    expect(params.get('pageSize')).toBe('10');
  });

  it('scopes to the per-provider endpoint when providerId is passed', async () => {
    mockGet.mockResolvedValue(makePage([]));

    const { result } = renderHook(
      () => useProviderModelsInfinite({ q: 'wizper' }, { providerId: 'fal' }),
      { wrapper: createWrapper() }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet.mock.calls[0][0]).toContain('models/providers/fal/models?');
  });

  it('skips empty filters entirely', async () => {
    mockGet.mockResolvedValue(makePage([]));

    const { result } = renderHook(() => useProviderModelsInfinite({}), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const params = new URLSearchParams((mockGet.mock.calls[0][0] as string).split('?')[1]);
    expect([...params.keys()]).toEqual(['pageSize']);
  });

  it('passes the cursor when fetching the next page', async () => {
    mockGet
      .mockResolvedValueOnce(makePage([{ providerModelId: 'a' }], 'cursor-2'))
      .mockResolvedValueOnce(makePage([{ providerModelId: 'b' }], null));

    const { result } = renderHook(() => useProviderModelsInfinite({}), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(true);

    await act(async () => {
      await result.current.fetchNextPage();
    });

    await waitFor(() => expect(result.current.data?.pages).toHaveLength(2));
    const secondUrl = mockGet.mock.calls[1][0] as string;
    expect(new URLSearchParams(secondUrl.split('?')[1]).get('cursor')).toBe('cursor-2');
    expect(result.current.hasNextPage).toBe(false);
  });
});

describe('useTestModel', () => {
  beforeEach(() => vi.clearAllMocks());

  it('posts to models/test and unwraps the data envelope', async () => {
    mockPost.mockResolvedValue({
      data: {
        ok: true,
        testType: 'chat',
        latencyMs: 812,
        provider: { id: 'bedrock', modelId: 'anthropic.claude-3-haiku', region: 'us-east-1' },
        output: { textPreview: 'I am operational.' },
        usage: { inputTokens: 12, outputTokens: 6 },
      },
    });

    const { result } = renderHook(() => useTestModel(), { wrapper: createWrapper() });

    await act(async () => {
      await result.current.mutateAsync({
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-haiku',
        testType: 'chat',
        prompt: 'ping',
      });
    });

    expect(mockPost).toHaveBeenCalledWith('models/test', {
      providerId: 'bedrock',
      providerModelId: 'anthropic.claude-3-haiku',
      testType: 'chat',
      prompt: 'ping',
    });
    await waitFor(() => expect(result.current.data?.ok).toBe(true));
    expect(result.current.data?.output?.textPreview).toBe('I am operational.');
  });

  it('surfaces ok:false verdicts as data, not errors', async () => {
    mockPost.mockResolvedValue({
      data: {
        ok: false,
        testType: 'chat',
        latencyMs: 300,
        provider: { id: 'bedrock', modelId: 'x', region: 'us-east-1' },
        error: {
          code: 'MODEL_ACCESS_DENIED',
          message: 'not subscribed',
          hint: 'aws-marketplace:Subscribe',
        },
      },
    });

    const { result } = renderHook(() => useTestModel(), { wrapper: createWrapper() });

    await act(async () => {
      await result.current.mutateAsync({ providerId: 'bedrock', providerModelId: 'x' });
    });

    expect(result.current.isError).toBe(false);
    await waitFor(() => expect(result.current.data?.ok).toBe(false));
    expect(result.current.data?.error?.code).toBe('MODEL_ACCESS_DENIED');
  });
});
