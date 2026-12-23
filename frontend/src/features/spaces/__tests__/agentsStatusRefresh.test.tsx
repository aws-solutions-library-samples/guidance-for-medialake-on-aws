/**
 * Session status: the refresh while Agents is open (retest S04) and the newest run winning even
 * when it is a cancelled one (S05).
 */
import { act, cleanup, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', () => ({ api: { get } }));
// The session list the chat store holds; a test changes it and re-renders, as a send would.
const chat = vi.hoisted(() => ({ sessions: [] as Array<{ id: string; messageCount: number }> }));
vi.mock('@/features/chat/store', () => ({ useChatSessions: () => chat.sessions }));

import { statusBySession, useSessionStatuses } from '@/spaces/agents/src/sessionStatus';

afterEach(() => {
  vi.useRealTimers();
  focusManager.setFocused(undefined);
  get.mockReset();
});

const wrap = (client: QueryClient) =>
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };

describe('status refresh', () => {
  it('reads every 10 s while open and focused, not while hidden, not after unmount', async () => {
    vi.useFakeTimers();
    get.mockResolvedValue({ data: { items: [], pagination: { hasMore: false } } });
    const { unmount } = renderHook(() => useSessionStatuses(), {
      wrapper: wrap(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    const first = get.mock.calls.length;
    expect(first).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(get.mock.calls.length - first).toBe(3);
    focusManager.setFocused(false);
    const hidden = get.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(get.mock.calls.length).toBe(hidden);
    focusManager.setFocused(true);
    unmount();
    const gone = get.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(get.mock.calls.length).toBe(gone);
  });
});

const runs = (status: string, sessionId = 's1') => ({
  data: { items: [{ sessionId, status }], pagination: { hasMore: false } },
});
let rerenderHook: (() => void) | null = null;
const setSessions = (list: Array<{ id: string; messageCount: number }>) =>
  act(() => {
    chat.sessions = list;
    rerenderHook?.();
  });

describe('status follows a run as it starts and ends', () => {
  const mount = () => {
    const hook = renderHook(() => useSessionStatuses(), {
      wrapper: wrap(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
    });
    rerenderHook = () => hook.rerender();
    return hook;
  };
  const tick = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

  afterEach(() => {
    cleanup(); // no auto-cleanup here: an earlier hook would otherwise keep reading
    rerenderHook = null;
    chat.sessions = [];
  });

  it('reads at once when a message is sent, not at the next 10 s read', async () => {
    vi.useFakeTimers();
    setSessions([{ id: 's1', messageCount: 0 }]);
    get.mockResolvedValue(runs('completed'));
    const { result } = mount();
    await tick(100);
    expect(get).toHaveBeenCalledTimes(1);
    get.mockResolvedValue(runs('running'));
    setSessions([{ id: 's1', messageCount: 1 }]);
    await tick(100);
    expect(get).toHaveBeenCalledTimes(2);
    expect(result.current.get('s1')).toBe('running');
  });

  it('a first message in a new session reads at once', async () => {
    vi.useFakeTimers();
    get.mockResolvedValue(runs('completed', 'old'));
    mount();
    await tick(100);
    get.mockResolvedValue(runs('starting', 'new'));
    setSessions([{ id: 'new', messageCount: 1 }]);
    await tick(100);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('while a run is going it reads every 3 s, so the end shows within 3 s', async () => {
    vi.useFakeTimers();
    get.mockResolvedValue(runs('running'));
    const { result } = mount();
    await tick(100);
    expect(result.current.get('s1')).toBe('running');
    get.mockResolvedValue(runs('completed'));
    await tick(3_100);
    expect(result.current.get('s1')).toBe('idle');
  });

  it('goes back to 10 s once nothing runs and no message was just sent', async () => {
    vi.useFakeTimers();
    get.mockResolvedValue(runs('completed'));
    mount();
    await tick(100);
    const first = get.mock.calls.length;
    await tick(9_000);
    expect(get.mock.calls.length).toBe(first);
    await tick(1_500);
    expect(get.mock.calls.length).toBe(first + 1);
  });

  it('after a send, keeps reading every 3 s for 15 s until the run shows, then slows', async () => {
    vi.useFakeTimers();
    get.mockResolvedValue(runs('completed'));
    mount();
    await tick(100);
    setSessions([{ id: 's1', messageCount: 1 }]);
    await tick(100);
    const afterSend = get.mock.calls.length; // the immediate read
    await tick(9_000); // the run is not on the server yet: 3 more reads, not 0
    expect(get.mock.calls.length - afterSend).toBe(3);
    get.mockResolvedValue(runs('running'));
    await tick(3_100);
    expect(get.mock.calls.length - afterSend).toBe(4);
  });

  it('a needs-input session does not read fast (nothing to catch until the person answers)', async () => {
    vi.useFakeTimers();
    get.mockResolvedValue(runs('awaiting-input'));
    const { result } = mount();
    await tick(100);
    expect(result.current.get('s1')).toBe('needs-input');
    const first = get.mock.calls.length;
    await tick(9_000);
    expect(get.mock.calls.length).toBe(first);
  });
});

describe('newest run wins', () => {
  it('a newest cancelled run makes the session idle over an older running one', () => {
    expect(
      statusBySession([
        { sessionId: 's1', status: 'cancelled' },
        { sessionId: 's1', status: 'running' },
      ]).get('s1')
    ).toBe('idle');
  });
});
