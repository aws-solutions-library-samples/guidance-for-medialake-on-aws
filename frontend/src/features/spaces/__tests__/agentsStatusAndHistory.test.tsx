/**
 * Agents: session status from `GET /agents/runs` (requirement 16a) and the conversation
 * history the tabs are rebuilt from.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('@/shared/api', () => ({ api }));

import {
  sessionStatusOfRun,
  statusBySession,
  useSessionStatuses,
} from '@/spaces/agents/src/sessionStatus';
import { historyFromThread } from '@/spaces/agents/src/threadHistory';

describe('run status to session status (requirement 16a table)', () => {
  const cases: [string, string][] = [
    ['starting', 'running'],
    ['running', 'running'],
    ['awaiting-input', 'needs-input'],
    ['awaiting-approval', 'needs-input'],
    ['awaiting-authorization', 'needs-input'],
    ['failed', 'failed'],
    ['outcome-unknown', 'failed'],
    ['completed', 'idle'],
    ['cancelled', 'idle'],
    ['partial', 'idle'],
  ];
  it.each(cases)('%s shows as %s', (run, shown) => {
    expect(sessionStatusOfRun(run)).toBe(shown);
  });

  it('a status the table does not know shows as idle', () => {
    expect(sessionStatusOfRun('brand-new-status')).toBe('idle');
  });
});

describe('statusBySession', () => {
  it('takes the newest run of each session (the list is newest first)', () => {
    const map = statusBySession([
      { sessionId: 's1', status: 'running' },
      { sessionId: 's2', status: 'failed' },
      { sessionId: 's1', status: 'failed' },
    ]);
    expect(map.get('s1')).toBe('running');
    expect(map.get('s2')).toBe('failed');
  });

  it('a session with no run in the list has no entry (the caller shows idle)', () => {
    expect(statusBySession([{ sessionId: 's1', status: 'failed' }]).has('s9')).toBe(false);
  });

  it('skips runs with no session id', () => {
    expect(
      statusBySession([{ sessionId: null, status: 'failed' }, { status: 'failed' }]).size
    ).toBe(0);
  });
});

describe('useSessionStatuses', () => {
  beforeEach(() => {
    api.get.mockReset();
  });
  const Wrapper = ({ children }: { children: ReactNode }) => {
    const [client] = useState(
      () => new QueryClient({ defaultOptions: { queries: { retry: false } } })
    );
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };

  it('asks for the largest page and maps the answer', async () => {
    api.get.mockResolvedValue({
      data: {
        items: [{ sessionId: 's1', status: 'awaiting-approval' }],
        pagination: { hasMore: false },
      },
    });
    const { result } = renderHook(() => useSessionStatuses(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.get('s1')).toBe('needs-input'));
    expect(api.get).toHaveBeenCalledWith('agents/runs?pageSize=100&kind=chat');
  });

  it('is empty (everything idle) while loading and when the read fails', async () => {
    api.get.mockImplementation(async () => {
      throw new Error('offline');
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useSessionStatuses(), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    expect(result.current.size).toBe(0);
    await waitFor(() =>
      expect(client.getQueryState(['agents-space', 'session-status'])?.status).toBe('error')
    );
    expect(result.current.size).toBe(0);
  });
});

describe('historyFromThread', () => {
  it('maps user messages and the tool calls of assistant messages, in order', () => {
    const history = historyFromThread([
      { id: 'u1', role: 'user', content: [{ type: 'text', text: 'find' }] },
      {
        id: 'a1',
        role: 'assistant',
        content: [
          { type: 'text', text: 'ok' },
          {
            type: 'tool-call',
            toolCallId: 'c1',
            toolName: 'search_assets',
            args: { q: 'x' },
            result: 'r',
          },
          { type: 'tool-call', toolCallId: 'c2', toolName: 'get_asset', args: { asset_id: 'A' } },
        ],
      },
    ]);
    expect(history).toEqual([
      { id: 'u1', role: 'user', calls: [] },
      {
        id: 'a1',
        role: 'assistant',
        calls: [
          { id: 'c1', name: 'search_assets', args: { q: 'x' }, result: 'r' },
          { id: 'c2', name: 'get_asset', args: { asset_id: 'A' }, result: undefined },
        ],
      },
    ]);
  });

  it('treats a system message as neither, and a string content as no calls', () => {
    const history = historyFromThread([
      { id: 's', role: 'system', content: [] },
      { id: 'a', role: 'assistant', content: 'plain text' as unknown as never },
    ]);
    expect(history).toEqual([{ id: 'a', role: 'assistant', calls: [] }]);
  });

  it('gives a call with no arguments an empty object', () => {
    const [m] = historyFromThread([
      {
        id: 'a',
        role: 'assistant',
        content: [{ type: 'tool-call', toolCallId: 'c', toolName: 'search_assets' }],
      },
    ]);
    expect(m.calls[0].args).toEqual({});
  });
});
