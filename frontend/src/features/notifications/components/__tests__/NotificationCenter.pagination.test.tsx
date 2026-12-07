/**
 * The notification center loads the newest 100 notifications, then 100 more
 * each time the user asks, following the API's cursor.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const list = vi.fn();
vi.mock('../../api/client', () => ({
  notificationApi: {
    list: (...a: unknown[]) => list(...a),
    getUnreadCount: vi.fn(async () => ({ count: 0 })),
  },
}));
vi.mock('@/shared/toast', () => ({
  toast: Object.assign(vi.fn(), { error: vi.fn(), info: vi.fn(), dismiss: vi.fn() }),
}));

import { NotificationCenter } from '../NotificationCenter';
import { getNotificationUIActions } from '../../store';
import { NOTIFICATION_PAGE_SIZE } from '../../api/queries';

const items = (from: number, n: number) =>
  Array.from({ length: n }, (_, i) => ({
    notificationId: `n${from + i}`,
    type: 'comment_mention',
    title: `Mention ${from + i}`,
    body: '',
    read: true,
    severity: 'info',
    priority: 'normal',
    createdAt: new Date(Date.UTC(2026, 0, 1) - (from + i) * 1000).toISOString(),
  }));

const response = (from: number, n: number, nextCursor: string | null) => ({
  data: {
    items: items(from, n),
    pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: n },
  },
});

describe('NotificationCenter pagination', () => {
  beforeEach(() => {
    list.mockReset();
    getNotificationUIActions().openPanel();
  });

  it('requests 100 at a time and appends the next page on Load more', async () => {
    list
      .mockResolvedValueOnce(response(0, NOTIFICATION_PAGE_SIZE, 'cursor-1'))
      .mockResolvedValueOnce(response(NOTIFICATION_PAGE_SIZE, 20, null));
    const user = userEvent.setup();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <NotificationCenter />
      </QueryClientProvider>
    );

    await screen.findByText('Mention 0');
    expect(list).toHaveBeenNthCalledWith(1, { pageSize: NOTIFICATION_PAGE_SIZE });
    expect(screen.queryByText(`Mention ${NOTIFICATION_PAGE_SIZE}`)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /load more/i }));
    await screen.findByText(`Mention ${NOTIFICATION_PAGE_SIZE}`);
    expect(list).toHaveBeenNthCalledWith(2, {
      pageSize: NOTIFICATION_PAGE_SIZE,
      cursor: 'cursor-1',
    });
    // Last page reached: no further Load more.
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /load more/i })).not.toBeInTheDocument()
    );
  });

  it('shows no Load more when everything fits on one page', async () => {
    list.mockResolvedValueOnce(response(0, 3, null));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <NotificationCenter />
      </QueryClientProvider>
    );
    await screen.findByText('Mention 0');
    expect(screen.queryByRole('button', { name: /load more/i })).not.toBeInTheDocument();
  });
});
