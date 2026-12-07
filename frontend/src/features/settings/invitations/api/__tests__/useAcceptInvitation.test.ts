/**
 * useAcceptInvitation must re-mint the JWT after a successful accept.
 *
 * A first-time invitee's token has no custom:tenant_id (they had no membership
 * when it was minted). Accepting creates the membership, but until the token is
 * refreshed every tenant API call is still rejected — so the hook refreshes and
 * then invalidates all queries, in that order, and only on success.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const mockPost = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

const mockForceTokenRefreshAndUpdate = vi.fn();
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({
    forceTokenRefreshAndUpdate: mockForceTokenRefreshAndUpdate,
  }),
}));

import { useAcceptInvitation } from '../invitationHooks';

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    queryClient,
    wrapper: ({ children }: { children: ReactNode }) =>
      QueryClientProvider({ client: queryClient, children }),
  };
}

describe('useAcceptInvitation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockForceTokenRefreshAndUpdate.mockResolvedValue(undefined);
  });

  it('posts the token, then refreshes the JWT, then invalidates queries', async () => {
    const order: string[] = [];
    mockPost.mockImplementation(async () => {
      order.push('post');
      return { data: { tenantId: 't1', role: 'editor', status: 'accepted' } };
    });
    mockForceTokenRefreshAndUpdate.mockImplementation(async () => {
      order.push('refresh');
    });
    const { queryClient, wrapper } = createWrapper();
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries').mockImplementation(async () => {
      order.push('invalidate');
    });

    const { result } = renderHook(() => useAcceptInvitation(), { wrapper });
    const data = await result.current.mutateAsync('tok-123');

    expect(mockPost).toHaveBeenCalledWith('invitations/accept', { token: 'tok-123' });
    expect(order).toEqual(['post', 'refresh', 'invalidate']);
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(data).toEqual({ tenantId: 't1', role: 'editor', status: 'accepted' });
  });

  it('does not refresh or invalidate when the accept fails', async () => {
    mockPost.mockRejectedValue(new Error('403'));
    const { queryClient, wrapper } = createWrapper();
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => useAcceptInvitation(), { wrapper });
    await expect(result.current.mutateAsync('tok-bad')).rejects.toThrow('403');

    expect(mockForceTokenRefreshAndUpdate).not.toHaveBeenCalled();
    expect(invalidate).not.toHaveBeenCalled();
  });
});
