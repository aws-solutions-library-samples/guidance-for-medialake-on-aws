/**
 * Connector create and update — read-your-writes optimistic cache tests.
 *
 * `useCreateConnector` routes through the shared `createResourceHooks` factory. This
 * verifies the factory hook optimistically inserts the authoritative connector into the
 * list cache immediately, and does NOT invalidate the list synchronously (which would
 * refetch the lagging read store and hide the just-created connector).
 *
 * `useUpdateConnector` is its own hook because an update's `config` is a JSON merge
 * patch: spread over the cached connector the way the factory does, it would replace
 * the stored settings with the patch until the response arrived.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import {
  useCreateConnector,
  useProvisionConnector,
  useUpdateConnector,
  connectorKeys,
} from '@/features/connectors/api';
import type {
  Connector,
  ConnectorFilters,
  CreateConnectorInput,
} from '@/features/connectors/types';

const flatKey = connectorKeys.list({} as ConnectorFilters);

function makeConnector(connectorId: string, name = connectorId): Connector {
  return {
    connectorId,
    name,
    connectorType: 's3',
    status: 'active',
    config: {
      bucketName: 'bucket',
      bucketRegion: 'us-east-1',
      prefixFilter: { include: ['media/'], exclude: [] },
      maxConcurrency: 10,
    },
    capabilities: ['browse', 'sync', 'upload'],
    ownership: 'customer',
    objectCount: 0,
    totalSize: 0,
    tenantId: 't-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
  };
}

const input: CreateConnectorInput = {
  name: 'New Connector',
  connectorType: 's3',
  config: { bucketName: 'bucket' },
};

let queryClient: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
});

afterEach(() => {
  vi.useRealTimers();
  queryClient.clear();
});

describe('useCreateConnector (factory) — optimistic insert', () => {
  it('sends the type and its settings as config', async () => {
    queryClient.setQueryData(flatKey, []);
    vi.mocked(api.post).mockResolvedValue({ data: makeConnector('c2') } as never);

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input);
    });

    expect(api.post).toHaveBeenCalledWith('connectors', input, {
      headers: { 'Idempotency-Key': expect.any(String) },
    });
  });

  it('inserts the authoritative connector at the top of the list immediately', async () => {
    queryClient.setQueryData(flatKey, [makeConnector('c1')]);
    vi.mocked(api.post).mockResolvedValue({ data: makeConnector('c2', 'New Connector') } as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input);
    });

    expect((queryClient.getQueryData(flatKey) as Connector[]).map((c) => c.connectorId)).toEqual([
      'c2',
      'c1',
    ]);
    // No synchronous invalidate (that would race the OpenSearch projection).
    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it('runs a consumer-provided onSuccess in addition to the factory insert', async () => {
    queryClient.setQueryData(flatKey, []);
    vi.mocked(api.post).mockResolvedValue({ data: makeConnector('c2') } as never);
    const consumerOnSuccess = vi.fn();

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input, { onSuccess: consumerOnSuccess });
    });

    expect((queryClient.getQueryData(flatKey) as Connector[]).map((c) => c.connectorId)).toEqual([
      'c2',
    ]);
    expect(consumerOnSuccess).toHaveBeenCalledTimes(1);
  });

  it('does not insert when the create request fails', async () => {
    queryClient.setQueryData(flatKey, [makeConnector('c1')]);
    vi.mocked(api.post).mockRejectedValue(new Error('boom'));

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync(input)).rejects.toThrow();
    });

    expect((queryClient.getQueryData(flatKey) as Connector[]).map((c) => c.connectorId)).toEqual([
      'c1',
    ]);
  });
});

describe('useUpdateConnector — the settings patch applied as the server applies it', () => {
  const patch = {
    name: 'Renamed',
    config: { maxConcurrency: null, dedupStrategy: 'merge', prefixFilter: { exclude: ['tmp/'] } },
  };

  it('PATCHes the update as given', async () => {
    vi.mocked(api.patch).mockResolvedValue({ data: makeConnector('c1') } as never);

    const { result } = renderHook(() => useUpdateConnector(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ id: 'c1', data: patch });
    });

    expect(api.patch).toHaveBeenCalledWith('connectors/c1', patch);
  });

  it('merges the patch into the cached settings while the request is in flight', async () => {
    queryClient.setQueryData(connectorKeys.detail('c1'), makeConnector('c1'));
    queryClient.setQueryData(flatKey, [makeConnector('c1')]);
    let settle: (value: unknown) => void = () => undefined;
    vi.mocked(api.patch).mockReturnValue(new Promise((resolve) => (settle = resolve)) as never);

    const { result } = renderHook(() => useUpdateConnector(), { wrapper });
    act(() => {
      result.current.mutate({ id: 'c1', data: patch });
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    const expected = {
      // The settings the patch does not carry — the identity — stay.
      bucketName: 'bucket',
      bucketRegion: 'us-east-1',
      // Objects merge; null clears.
      prefixFilter: { include: ['media/'], exclude: ['tmp/'] },
      dedupStrategy: 'merge',
    };
    const detail = queryClient.getQueryData<Connector>(connectorKeys.detail('c1'))!;
    expect(detail.name).toBe('Renamed');
    expect(detail.config).toEqual(expected);
    expect((queryClient.getQueryData(flatKey) as Connector[])[0]!.config).toEqual(expected);

    // The server's answer then replaces the guess.
    const authoritative = { ...makeConnector('c1', 'Renamed'), config: { bucketName: 'bucket' } };
    await act(async () => {
      settle({ data: authoritative });
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(queryClient.getQueryData(connectorKeys.detail('c1'))).toEqual(authoritative);
  });

  it('restores the cached connector when the update is refused', async () => {
    const before = makeConnector('c1');
    queryClient.setQueryData(connectorKeys.detail('c1'), before);
    queryClient.setQueryData(flatKey, [before]);
    vi.mocked(api.patch).mockRejectedValue(new Error('IMMUTABLE_SETTING'));

    const { result } = renderHook(() => useUpdateConnector(), { wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync({ id: 'c1', data: patch })).rejects.toThrow();
    });

    expect(queryClient.getQueryData(connectorKeys.detail('c1'))).toEqual(before);
    expect(queryClient.getQueryData(flatKey)).toEqual([before]);
  });
});

describe('useCreateConnector — asynchronous create', () => {
  const provisioningConnector = (): Connector => ({
    ...makeConnector('c9', 'New Connector'),
    status: 'provisioning',
    provisioning: { state: 'running', step: 1, totalSteps: 9, stepKey: 'record' },
  });

  it('sends the wizard key as the Idempotency-Key header, not in the body', async () => {
    queryClient.setQueryData(flatKey, []);
    vi.mocked(api.post).mockResolvedValue({ data: provisioningConnector() } as never);

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ ...input, idempotencyKey: 'key-1' });
    });

    expect(api.post).toHaveBeenCalledWith('connectors', input, {
      headers: { 'Idempotency-Key': 'key-1' },
    });
  });

  it('takes the 202 answer as accepted: the provisioning connector lands in the caches', async () => {
    queryClient.setQueryData(flatKey, []);
    vi.mocked(api.post).mockResolvedValue({ data: provisioningConnector() } as never);

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    let created: Connector | undefined;
    await act(async () => {
      created = await result.current.mutateAsync({ ...input, idempotencyKey: 'key-1' });
    });

    expect(created?.status).toBe('provisioning');
    expect(
      queryClient.getQueryData<Connector>(connectorKeys.detail('c9'))?.provisioning?.step
    ).toBe(1);
    expect((queryClient.getQueryData(flatKey) as Connector[]).map((c) => c.connectorId)).toEqual([
      'c9',
    ]);
  });

  it.each([
    ['a timeout', { status: 408, code: 'TIMEOUT' }],
    ['a gateway timeout', { status: 504, code: 'INTERNAL_ERROR' }],
    ['a network failure', { status: 0, code: 'NETWORK_ERROR' }],
  ])('reads the list after %s and answers with the connector it finds', async (_name, failure) => {
    const { ApiError } = await import('@/shared/api');
    vi.mocked(api.post).mockRejectedValue(
      new ApiError({
        status: failure.status,
        error: {
          code: failure.code,
          message: 'x',
          correlationId: 'c',
          timestamp: new Date().toISOString(),
        },
      })
    );
    const existing = { ...provisioningConnector(), createdAt: new Date().toISOString() };
    vi.mocked(api.get).mockResolvedValue({
      data: { items: [makeConnector('c1'), existing] },
    } as never);

    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    let created: Connector | undefined;
    await act(async () => {
      created = await result.current.mutateAsync({ ...input, idempotencyKey: 'key-1' });
    });

    expect(created?.connectorId).toBe('c9');
    // One send only: the create is never repeated on its own.
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.get).toHaveBeenCalledWith('connectors', { suppressGlobalError: true });
  });

  it('fails when the list holds no such connector, and keeps a 4xx a failure without reading', async () => {
    const { ApiError } = await import('@/shared/api');
    const failure = (status: number, code: string) =>
      new ApiError({
        status,
        error: { code, message: 'x', correlationId: 'c', timestamp: new Date().toISOString() },
      });

    vi.mocked(api.post).mockRejectedValue(failure(504, 'INTERNAL_ERROR'));
    vi.mocked(api.get).mockResolvedValue({ data: { items: [makeConnector('c1')] } } as never);
    const { result } = renderHook(() => useCreateConnector(), { wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync(input)).rejects.toThrow();
    });
    expect(api.get).toHaveBeenCalledTimes(1);

    vi.mocked(api.get).mockClear();
    vi.mocked(api.post).mockRejectedValue(failure(409, 'COPY_TARGET_OVERLAP'));
    await act(async () => {
      await expect(result.current.mutateAsync(input)).rejects.toMatchObject({
        code: 'COPY_TARGET_OVERLAP',
      });
    });
    expect(api.get).not.toHaveBeenCalled();
  });
});

describe('useProvisionConnector', () => {
  it('posts to /provision and puts the answer, back in provisioning, into the caches', async () => {
    queryClient.setQueryData(flatKey, [{ ...makeConnector('c1'), status: 'error' }]);
    queryClient.setQueryData(connectorKeys.detail('c1'), {
      ...makeConnector('c1'),
      status: 'error',
    });
    vi.mocked(api.post).mockResolvedValue({
      data: {
        ...makeConnector('c1'),
        status: 'provisioning',
        provisioning: { state: 'running', step: 1, totalSteps: 9 },
      },
    } as never);

    const { result } = renderHook(() => useProvisionConnector(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('c1');
    });

    expect(api.post).toHaveBeenCalledWith('connectors/c1/provision');
    expect(queryClient.getQueryData<Connector>(connectorKeys.detail('c1'))?.status).toBe(
      'provisioning'
    );
    expect((queryClient.getQueryData(flatKey) as Connector[])[0].provisioning?.state).toBe(
      'running'
    );
  });
});
