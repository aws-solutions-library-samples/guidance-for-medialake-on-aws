/** Entity writes made from the page insert the caller's own Activity row. */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: vi.fn(), put: vi.fn(), patch: vi.fn(), post: vi.fn(), delete: vi.fn() },
  };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
const auth = vi.hoisted(() => ({ id: 'u-me' as string | undefined }));
vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => (auth.id ? { id: auth.id } : null),
}));

import { api } from '@/shared/api';
import {
  useCreateRelationship,
  useDeleteRelationship,
  useUpdateEntity,
  useUpdateEntityNamespaceField,
} from '../index';
import { pendingActivityKey } from '../pendingActivity';
import type { ActivityItem } from '../lifecycle';

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(QueryClientProvider, { client }, children);
const pending = () => client.getQueryData<ActivityItem[]>(pendingActivityKey('e1')) ?? [];

beforeEach(() => {
  vi.clearAllMocks();
  auth.id = 'u-me';
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

describe('writes record Activity', () => {
  it('update: a pending entity.updated row with fields and versions', async () => {
    vi.mocked(api.patch).mockResolvedValue({
      data: {
        entityId: 'e1',
        entityTypeId: 'person',
        name: 'Anna',
        status: 'active',
        coreVersion: 4,
      },
    } as never);
    const { result } = renderHook(() => useUpdateEntity('e1'), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'Anna', aliases: [] });
    });
    expect(pending()).toHaveLength(1);
    expect(pending()[0]).toMatchObject({
      kind: 'entity.updated',
      pending: true,
      changedFields: ['name', 'aliases'],
      fromVersion: 3,
      toVersion: 4,
      actor: { id: 'u-me' },
    });
  });

  it('uses the activity the response carries, as authoritative', async () => {
    vi.mocked(api.patch).mockResolvedValue({
      data: {
        entityId: 'e1',
        entityTypeId: 'person',
        name: 'A',
        status: 'active',
        activity: {
          activityId: 'real#e1',
          kind: 'entity.updated',
          actor: { type: 'user', id: 'u-me' },
        },
      },
    } as never);
    const { result } = renderHook(() => useUpdateEntity('e1'), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'A' });
    });
    expect(pending()[0]).toMatchObject({ activityId: 'real#e1', pending: false });
  });

  it('metadata field write: a metadata.written row for the namespace and version', async () => {
    vi.mocked(api.patch).mockResolvedValue({
      data: {
        entityId: 'e1',
        complianceStatus: 'ok',
        results: [{ namespace: 'bio', version: 5, state: 'production' }],
      },
    } as never);
    const { result } = renderHook(() => useUpdateEntityNamespaceField('e1'), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ namespace: 'bio', field: 'summary', value: 'x' });
    });
    expect(pending()[0]).toMatchObject({
      kind: 'metadata.written',
      namespace: 'bio',
      changedFields: ['summary'],
      toVersion: 5,
    });
  });

  it('link and unlink: relationship rows', async () => {
    vi.mocked(api.post).mockResolvedValue({ data: { id: 'r1' } } as never);
    vi.mocked(api.delete).mockResolvedValue(undefined as never);
    const create = renderHook(() => useCreateRelationship('e1'), { wrapper });
    const remove = renderHook(() => useDeleteRelationship('e1'), { wrapper });
    await act(async () => {
      await create.result.current.mutateAsync({
        relationshipType: 'interviewee',
        targetEntityId: 'e2',
      });
      await remove.result.current.mutateAsync('r1');
    });
    expect(pending().map((r) => r.kind)).toEqual(['relationship.removed', 'relationship.added']);
    expect(pending()[1].related?.[0]).toMatchObject({ id: 'e2', role: 'interviewee' });
  });

  it('a failed write records nothing', async () => {
    vi.mocked(api.patch).mockRejectedValue(new Error('conflict'));
    const { result } = renderHook(() => useUpdateEntity('e1'), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'x' }).catch(() => undefined);
    });
    expect(pending()).toEqual([]);
  });

  it('a signed-out session records nothing but the write still succeeds', async () => {
    auth.id = undefined;
    vi.mocked(api.patch).mockResolvedValue({
      data: { entityId: 'e1', entityTypeId: 'person', name: 'x', status: 'active' },
    } as never);
    const { result } = renderHook(() => useUpdateEntity('e1'), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'x' });
    });
    expect(pending()).toEqual([]);
  });
});
