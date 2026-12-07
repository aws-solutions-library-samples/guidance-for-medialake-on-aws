/**
 * Creating a user puts the new row in the list at once (read-your-writes), and that
 * row carries the name the admin typed.
 *
 * `POST /users` answers with the id, email, status and role but not the names, so the
 * optimistic row showed the email where the name goes until the list reconciled.
 * Found by a UI page walk.
 */

import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { createElement } from 'react';

const mockPost = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return { ...actual, api: { post: (...args: unknown[]) => mockPost(...args) } };
});

import { useCreateUser } from '../api/usersHooks';
import { userAdminKeys } from '../api/userKeys';

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const listKey = [...userAdminKeys.lists(), { page: 1 }];
  // The users-admin list caches the raw single-page response, `{ data: { items } }`.
  client.setQueryData(listKey, { data: { items: [], pagination: {} } });
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  return { client, listKey, wrapper };
}

function rows(client: QueryClient, key: readonly unknown[]) {
  const cached = client.getQueryData<{ data: { items: Array<Record<string, unknown>> } }>(key);
  return cached?.data.items ?? [];
}

describe('useCreateUser', () => {
  beforeEach(() => vi.clearAllMocks());

  it('fills the inserted row with the names from the form', async () => {
    mockPost.mockResolvedValue({
      data: {
        userId: 'u-1',
        email: 'a@b.test',
        userStatus: 'FORCE_CHANGE_PASSWORD',
        enabled: true,
      },
    });
    const { client, listKey, wrapper } = setup();
    const { result } = renderHook(() => useCreateUser(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({ email: 'a@b.test', givenName: 'Uma', familyName: 'Lee' });
    });

    const inserted = rows(client, listKey).find((r) => r.userId === 'u-1');
    expect(inserted).toMatchObject({ email: 'a@b.test', givenName: 'Uma', familyName: 'Lee' });
  });

  it('keeps the names the API returned when it returns them', async () => {
    mockPost.mockResolvedValue({
      data: {
        userId: 'u-2',
        email: 'c@d.test',
        givenName: 'Server',
        enabled: true,
        userStatus: 'X',
      },
    });
    const { client, listKey, wrapper } = setup();
    const { result } = renderHook(() => useCreateUser(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({ email: 'c@d.test', givenName: 'Typed' });
    });

    expect(rows(client, listKey).find((r) => r.userId === 'u-2')).toMatchObject({
      givenName: 'Server',
      familyName: null,
    });
  });
});
