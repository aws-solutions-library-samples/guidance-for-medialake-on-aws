/**
 * A 404 from mark-read or dismiss is "already gone", not a failure.
 *
 * The API now answers 404 when the caller has no such notification (dismissed in
 * another tab, for instance). Treating that as an error rolled the optimistic
 * change back — the dismissed row reappeared — and toasted a failure for an
 * outcome the user wanted. Any other error still rolls back and reports.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { ApiError } from '@/shared/api/errors';

const toastError = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: Object.assign(vi.fn(), {
    error: (...args: unknown[]) => toastError(...args),
    info: vi.fn(),
    dismiss: vi.fn(),
  }),
}));

const dismiss = vi.fn();
const markAsRead = vi.fn();
vi.mock('../client', () => ({
  notificationApi: {
    dismiss: (...args: unknown[]) => dismiss(...args),
    markAsRead: (...args: unknown[]) => markAsRead(...args),
  },
}));

import { useDismissNotification, useMarkAsRead } from '../mutations';
import { notificationKeys } from '../keys';

const apiError = (status: number) =>
  new ApiError({ status, error: { code: 'X', message: 'x' } } as never);

const LIST = {
  data: {
    items: [{ notificationId: 'n-1', read: false, title: 't', body: '', type: 'comment_mention' }],
    pagination: {},
  },
};

function setup<T>(useHook: () => T) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  });
  const listKey = [...notificationKeys.lists(), {}];
  client.setQueryData(listKey, LIST);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const hook = renderHook(useHook, { wrapper });
  const items = () =>
    (client.getQueryData(listKey) as typeof LIST).data.items as Array<{
      notificationId: string;
      read: boolean;
    }>;
  return { ...hook, items };
}

describe('dismiss', () => {
  beforeEach(() => {
    toastError.mockReset();
    dismiss.mockReset();
  });

  it('keeps the row removed and stays quiet on 404', async () => {
    dismiss.mockRejectedValueOnce(apiError(404));
    const { result, items } = setup(() => useDismissNotification());
    await act(async () => {
      await result.current.mutateAsync('n-1').catch(() => {});
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(items()).toEqual([]);
    expect(toastError).not.toHaveBeenCalled();
  });

  it('restores the row and reports any other failure', async () => {
    dismiss.mockRejectedValueOnce(apiError(500));
    const { result, items } = setup(() => useDismissNotification());
    await act(async () => {
      await result.current.mutateAsync('n-1').catch(() => {});
    });
    expect(items().map((n) => n.notificationId)).toEqual(['n-1']);
    expect(toastError).toHaveBeenCalled();
  });
});

describe('mark as read', () => {
  beforeEach(() => {
    toastError.mockReset();
    markAsRead.mockReset();
  });

  it('stays quiet on 404', async () => {
    markAsRead.mockRejectedValueOnce(apiError(404));
    const { result } = setup(() => useMarkAsRead());
    await act(async () => {
      await result.current.mutateAsync('n-1').catch(() => {});
    });
    expect(toastError).not.toHaveBeenCalled();
  });

  it('rolls back and reports any other failure', async () => {
    markAsRead.mockRejectedValueOnce(apiError(503));
    const { result, items } = setup(() => useMarkAsRead());
    await act(async () => {
      await result.current.mutateAsync('n-1').catch(() => {});
    });
    expect(items()[0].read).toBe(false);
    expect(toastError).toHaveBeenCalled();
  });
});
