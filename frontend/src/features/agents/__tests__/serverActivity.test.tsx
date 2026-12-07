/**
 * The server detail page's Activity tab lists the server's
 * registry changes and recent tool calls, newest first, with "Load more" for
 * the next page. A tool call shows the tool, the outcome and when, never who
 * called it. A caller who may not manage the server sees a note instead.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => getMock(...a) },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? k }),
}));

import { ServerActivity } from '../servers/ServerActivity';

const page = (items: unknown[], nextCursor: string | null) => ({
  data: { items, pagination: { nextCursor, hasMore: Boolean(nextCursor) } },
});

function wrap(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe('ServerActivity', () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it('lists changes and calls, and loads the next page', async () => {
    getMock.mockImplementation(async (url: string) =>
      String(url).includes('cursor=c2')
        ? page(
            [
              {
                kind: 'tool_called',
                occurredAt: '2026-11-07T20:00:00Z',
                toolId: 's___old',
                outcome: 'started',
              },
            ],
            null
          )
        : page(
            [
              {
                kind: 'tool_called',
                occurredAt: '2026-11-07T22:00:00Z',
                toolId: 's___echo',
                outcome: 'started',
                performedBy: null,
              },
              {
                kind: 'registry_changed',
                occurredAt: '2026-11-07T21:00:00Z',
                performedBy: 'admin-1',
                change: { event: 'McpServerSuspended' },
              },
            ],
            'c2'
          )
    );
    wrap(<ServerActivity serverId="srv-1" />);
    expect(await screen.findByText('s___echo')).toBeTruthy();
    expect(screen.getByText('McpServerSuspended')).toBeTruthy();
    expect(screen.getByText('admin-1')).toBeTruthy();
    expect(getMock.mock.calls[0][0]).toBe('agents/mcp-servers/srv-1/activity');
    await userEvent.click(screen.getByRole('button', { name: 'Load more' }));
    expect(await screen.findByText('s___old')).toBeTruthy();
    expect(getMock.mock.calls[1][0]).toBe('agents/mcp-servers/srv-1/activity?cursor=c2');
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull());
  });

  it('says so when the caller may not see it', async () => {
    getMock.mockImplementation(() => {
      throw Object.assign(new Error('nf'), { status: 404 });
    });
    wrap(<ServerActivity serverId="srv-1" />);
    expect(await screen.findByText(/whoever manages this server/i)).toBeTruthy();
  });

  it('says so when there is nothing yet', async () => {
    getMock.mockResolvedValue(page([], null));
    wrap(<ServerActivity serverId="srv-1" />);
    expect(await screen.findByText(/no activity/i)).toBeTruthy();
  });
});
