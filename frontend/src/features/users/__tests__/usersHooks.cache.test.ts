/**
 * The acting admin's users list and detail follow each write's response at once.
 *
 * The users list is served from an eventually consistent index, so refetching it
 * straight after a write can return the pre-write row. The hooks patch the cached
 * rows and the user's detail from the response, then reconcile after a delay.
 */

import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { createElement } from 'react';

const mockPost = vi.fn();
const mockPatch = vi.fn();
const mockDelete = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return {
    ...actual,
    api: {
      post: (...args: unknown[]) => mockPost(...args),
      patch: (...args: unknown[]) => mockPatch(...args),
      delete: (...args: unknown[]) => mockDelete(...args),
    },
  };
});

vi.mock('@/shared/api/apiClient', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api/apiClient');
  return { ...actual, api: { post: (...args: unknown[]) => mockPost(...args) } };
});

import {
  useBatchDeleteUsers,
  useBatchDisableUsers,
  useBatchEnableUsers,
  useDeleteUser,
  useDisableUser,
  useEnableUser,
  useResetUserPassword,
  useUpdateUser,
} from '../api/usersHooks';
import { userAdminKeys } from '../api/userKeys';

type Row = Record<string, unknown>;

const RECONCILE_DELAY_MS = 2_500;

function user(userId: string, overrides: Row = {}): Row {
  return {
    userId,
    email: `${userId}@example.test`,
    givenName: 'Given',
    familyName: 'Family',
    userStatus: 'CONFIRMED',
    enabled: true,
    ...overrides,
  };
}

function setup(users: Row[] = [user('u-1'), user('u-2')]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const listKey = [...userAdminKeys.lists(), { page: 1 }];
  client.setQueryData(listKey, { data: { items: users, pagination: {} } });
  for (const u of users) client.setQueryData(userAdminKeys.detail(String(u.userId)), { ...u });
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  return { client, listKey, wrapper, invalidate };
}

function row(client: QueryClient, key: readonly unknown[], userId: string) {
  const cached = client.getQueryData<{ data: { items: Row[] } }>(key);
  return cached?.data.items.find((r) => r.userId === userId);
}

function detail(client: QueryClient, userId: string) {
  return client.getQueryData<Row>(userAdminKeys.detail(userId));
}

/** How many times the whole users list was invalidated (a refetch of the index). */
function listInvalidations(invalidate: { mock: { calls: unknown[][] } }) {
  const lists = JSON.stringify(userAdminKeys.lists());
  return invalidate.mock.calls.filter(
    ([filters]) =>
      JSON.stringify((filters as { queryKey?: unknown } | undefined)?.queryKey) === lists
  ).length;
}

describe('users hooks follow the write response', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it.each([
    ['disable', useDisableUser, false],
    ['enable', useEnableUser, true],
  ] as const)(
    '%s patches the list and the detail, and refetches only after the delay',
    async (_name, hook, enabled) => {
      mockPost.mockResolvedValue({ data: { userId: 'u-1', enabled }, meta: {} });
      const seeded = setup([user('u-1', { enabled: !enabled })]);
      const { result } = renderHook(() => hook(), { wrapper: seeded.wrapper });

      await act(async () => {
        await result.current.mutateAsync({ id: 'u-1' });
      });

      expect(row(seeded.client, seeded.listKey, 'u-1')).toMatchObject({ enabled });
      expect(detail(seeded.client, 'u-1')).toMatchObject({ enabled });
      expect(listInvalidations(seeded.invalidate)).toBe(0);
      await act(async () => {
        vi.advanceTimersByTime(RECONCILE_DELAY_MS);
      });
      expect(listInvalidations(seeded.invalidate)).toBe(1);
    }
  );

  it('reset patches RESET_REQUIRED into the list and the detail', async () => {
    mockPost.mockResolvedValue({
      data: { userId: 'u-1', passwordReset: true, invitationResent: false },
    });
    const seeded = setup();
    const { result } = renderHook(() => useResetUserPassword(), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync({ id: 'u-1' });
    });

    expect(row(seeded.client, seeded.listKey, 'u-1')).toMatchObject({
      userStatus: 'RESET_REQUIRED',
    });
    expect(detail(seeded.client, 'u-1')).toMatchObject({ userStatus: 'RESET_REQUIRED' });
    expect(listInvalidations(seeded.invalidate)).toBe(0);
  });

  it('a re-sent invitation leaves a pending user pending', async () => {
    mockPost.mockResolvedValue({
      data: { userId: 'u-1', passwordReset: true, invitationResent: true },
    });
    const seeded = setup([user('u-1', { userStatus: 'FORCE_CHANGE_PASSWORD' })]);
    const { result } = renderHook(() => useResetUserPassword(), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync({ id: 'u-1' });
    });

    expect(row(seeded.client, seeded.listKey, 'u-1')).toMatchObject({
      userStatus: 'FORCE_CHANGE_PASSWORD',
    });
  });

  it('batch disable patches only the ids that succeeded', async () => {
    mockPost.mockResolvedValue({
      data: {
        total: 2,
        successful: 1,
        failed: 1,
        results: [
          { userId: 'u-1', status: 'success' },
          { userId: 'u-2', status: 'error', error: { reason: 'MULTI_TENANT_IDENTITY' } },
        ],
      },
    });
    const seeded = setup();
    const { result } = renderHook(() => useBatchDisableUsers(), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync(['u-1', 'u-2']);
    });

    expect(row(seeded.client, seeded.listKey, 'u-1')).toMatchObject({ enabled: false });
    expect(detail(seeded.client, 'u-1')).toMatchObject({ enabled: false });
    expect(row(seeded.client, seeded.listKey, 'u-2')).toMatchObject({ enabled: true });
    expect(listInvalidations(seeded.invalidate)).toBe(0);
  });

  it('batch enable patches only the ids that succeeded', async () => {
    mockPost.mockResolvedValue({
      data: {
        total: 2,
        successful: 1,
        failed: 1,
        results: [
          { userId: 'u-1', status: 'error', error: { reason: 'USER_NOT_FOUND' } },
          { userId: 'u-2', status: 'success' },
        ],
      },
    });
    const seeded = setup([user('u-1', { enabled: false }), user('u-2', { enabled: false })]);
    const { result } = renderHook(() => useBatchEnableUsers(), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync(['u-1', 'u-2']);
    });

    expect(row(seeded.client, seeded.listKey, 'u-1')).toMatchObject({ enabled: false });
    expect(row(seeded.client, seeded.listKey, 'u-2')).toMatchObject({ enabled: true });
  });

  it('batch delete removes only the ids that succeeded', async () => {
    mockPost.mockResolvedValue({
      data: {
        total: 2,
        successful: 1,
        failed: 1,
        results: [
          { userId: 'u-1', status: 'success' },
          { userId: 'u-2', status: 'error', error: { reason: 'SELF_TARGET' } },
        ],
      },
    });
    const seeded = setup();
    const { result } = renderHook(() => useBatchDeleteUsers(), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync(['u-1', 'u-2']);
    });

    expect(row(seeded.client, seeded.listKey, 'u-1')).toBeUndefined();
    expect(detail(seeded.client, 'u-1')).toBeUndefined();
    expect(row(seeded.client, seeded.listKey, 'u-2')).toBeDefined();
    expect(listInvalidations(seeded.invalidate)).toBe(0);
  });

  it('delete removes the detail cache', async () => {
    mockDelete.mockResolvedValue({ data: {} });
    const seeded = setup();
    const { result } = renderHook(() => useDeleteUser(), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync('u-1');
    });

    expect(row(seeded.client, seeded.listKey, 'u-1')).toBeUndefined();
    expect(detail(seeded.client, 'u-1')).toBeUndefined();
  });

  it('rename patches the detail cache', async () => {
    mockPatch.mockResolvedValue({ data: {} });
    const seeded = setup();
    const { result } = renderHook(() => useUpdateUser('u-1'), { wrapper: seeded.wrapper });

    await act(async () => {
      await result.current.mutateAsync({ givenName: 'After', familyName: 'Edited' });
    });

    expect(detail(seeded.client, 'u-1')).toMatchObject({
      givenName: 'After',
      familyName: 'Edited',
    });
    expect(row(seeded.client, seeded.listKey, 'u-1')).toMatchObject({
      givenName: 'After',
      familyName: 'Edited',
    });
  });
});
