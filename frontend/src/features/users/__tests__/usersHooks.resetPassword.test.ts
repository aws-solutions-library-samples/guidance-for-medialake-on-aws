/**
 * Resetting a still-pending user's password re-sends the invitation, and the hook
 * hands the page the endpoint's `invitationResent` flag so the toast names the email
 * that actually went out.
 *
 * The endpoint answers `{ data: { invitationResent }, meta }`. The hook returned that
 * raw body, so the flag read as undefined and "Invitation re-sent" was never shown.
 * Found by a UI page walk.
 */

import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { createElement } from 'react';

const mockPost = vi.fn();

vi.mock('@/shared/api/apiClient', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api/apiClient');
  return { ...actual, api: { post: (...args: unknown[]) => mockPost(...args) } };
});

import { useResetUserPassword } from '../api/usersHooks';

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return createElement(QueryClientProvider, { client }, children);
}

describe('useResetUserPassword', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([true, false])('returns invitationResent=%s from inside the envelope', async (resent) => {
    mockPost.mockResolvedValue({
      data: { userId: 'u-1', passwordReset: true, invitationResent: resent },
      meta: { requestId: 'r-1' },
    });
    const { result } = renderHook(() => useResetUserPassword(), { wrapper });

    let out: unknown;
    await act(async () => {
      out = await result.current.mutateAsync({ id: 'u-1' });
    });

    expect(mockPost).toHaveBeenCalledWith(
      expect.stringContaining('users/u-1/reset-password'),
      undefined
    );
    expect(out).toEqual({ userId: 'u-1', passwordReset: true, invitationResent: resent });
  });
});
