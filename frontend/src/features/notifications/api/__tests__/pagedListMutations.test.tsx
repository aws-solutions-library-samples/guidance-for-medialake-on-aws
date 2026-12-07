/**
 * Optimistic mark-read and dismiss reach the notification center's paged
 * (InfiniteData) cache as well as the single-page list cache.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query';
import type { ReactNode } from 'react';

vi.mock('@/shared/toast', () => ({
  toast: Object.assign(vi.fn(), { error: vi.fn(), info: vi.fn(), dismiss: vi.fn() }),
}));
const dismiss = vi.fn();
const markAsRead = vi.fn();
vi.mock('../client', () => ({
  notificationApi: {
    dismiss: (...a: unknown[]) => dismiss(...a),
    markAsRead: (...a: unknown[]) => markAsRead(...a),
  },
}));

import { useDismissNotification, useMarkAsRead } from '../mutations';
import { notificationKeys } from '../keys';

type Row = { notificationId: string; read: boolean };
type Page = { data: { items: Row[]; pagination: { nextCursor: string | null; hasMore: boolean } } };

const page = (ids: string[], nextCursor: string | null): Page => ({
  data: {
    items: ids.map((notificationId) => ({ notificationId, read: false })),
    pagination: { nextCursor, hasMore: nextCursor !== null },
  },
});

function setup<T>(useHook: () => T) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  });
  const key = notificationKeys.infiniteList({});
  client.setQueryData<InfiniteData<Page>>(key, {
    pages: [page(['a', 'b'], 'c1'), page(['c', 'd'], null)],
    pageParams: [undefined, 'c1'],
  });
  client.setQueryData(notificationKeys.unreadCount(), { count: 4 });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const hook = renderHook(useHook, { wrapper });
  const rows = () => client.getQueryData<InfiniteData<Page>>(key)!.pages.map((p) => p.data.items);
  const unread = () =>
    client.getQueryData<{ count: number }>(notificationKeys.unreadCount())!.count;
  return { ...hook, rows, unread };
}

describe('optimistic updates on the paged notification list', () => {
  beforeEach(() => {
    dismiss.mockReset();
    markAsRead.mockReset();
  });

  it('marks a notification on a later page as read', async () => {
    markAsRead.mockReturnValue(new Promise(() => {}));
    const { result, rows, unread } = setup(() => useMarkAsRead());
    await act(async () => {
      result.current.mutate('c');
    });
    expect(rows()[1].find((n) => n.notificationId === 'c')?.read).toBe(true);
    expect(unread()).toBe(3);
  });

  it('removes a dismissed notification from its page and counts it as unread', async () => {
    dismiss.mockReturnValue(new Promise(() => {}));
    const { result, rows, unread } = setup(() => useDismissNotification());
    await act(async () => {
      result.current.mutate('d');
    });
    expect(rows()).toEqual([
      [
        { notificationId: 'a', read: false },
        { notificationId: 'b', read: false },
      ],
      [{ notificationId: 'c', read: false }],
    ]);
    expect(unread()).toBe(3);
  });
});
