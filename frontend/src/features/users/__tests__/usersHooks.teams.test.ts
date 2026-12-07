/**
 * A user's teams are managed through the Teams API, which owns team membership.
 *
 * The Users service used to add people to teams by writing Cognito groups. Groups
 * are shared by every tenant and never created a Teams member row, so the token
 * (built from Teams' rows) would not have seen those teams at all.
 */

import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { createElement } from 'react';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockDelete = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return {
    ...actual,
    api: {
      get: (...args: unknown[]) => mockGet(...args),
      post: (...args: unknown[]) => mockPost(...args),
      delete: (...args: unknown[]) => mockDelete(...args),
    },
  };
});

import {
  useAddUserToTeams,
  useAvailableTeams,
  useRemoveUserFromTeam,
  useUserTeams,
} from '../api/usersHooks';

function createWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

describe('user team hooks call the Teams API', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("lists the user's teams with memberId and maps the names", async () => {
    mockGet.mockResolvedValue({ data: { items: [{ teamId: 'team_a', name: 'Editors' }] } });
    const { result } = renderHook(() => useUserTeams('u-1'), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(mockGet).toHaveBeenCalledWith('teams', { searchParams: { memberId: 'u-1' } });
    expect(result.current.data).toEqual([{ teamId: 'team_a', teamName: 'Editors' }]);
  });

  it('lists the tenant teams from GET /teams', async () => {
    mockGet.mockResolvedValue({ data: { items: [{ teamId: 'team_a', name: 'Editors' }] } });
    const { result } = renderHook(() => useAvailableTeams(), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(mockGet.mock.calls[0][0]).toBe('teams');
  });

  it('adds through each team and reports the ones that failed', async () => {
    mockPost.mockImplementation((url: string) =>
      url.includes('team_b') ? Promise.reject(new Error('400')) : Promise.resolve({})
    );
    const { result } = renderHook(() => useAddUserToTeams('u-1'), { wrapper: createWrapper() });

    let outcome: { successful: string[]; failed: string[] } | undefined;
    await act(async () => {
      outcome = await result.current.mutateAsync(['team_a', 'team_b']);
    });

    expect(mockPost).toHaveBeenCalledWith('teams/team_a/members', { userId: 'u-1' });
    expect(mockPost).toHaveBeenCalledWith('teams/team_b/members', { userId: 'u-1' });
    expect(outcome).toEqual({ successful: ['team_a'], failed: ['team_b'] });
  });

  it('removes through the team', async () => {
    mockDelete.mockResolvedValue(undefined);
    const { result } = renderHook(() => useRemoveUserFromTeam('u-1'), {
      wrapper: createWrapper(),
    });

    await act(async () => {
      await result.current.mutateAsync('team_a');
    });

    expect(mockDelete).toHaveBeenCalledWith('teams/team_a/members/u-1');
  });
});
