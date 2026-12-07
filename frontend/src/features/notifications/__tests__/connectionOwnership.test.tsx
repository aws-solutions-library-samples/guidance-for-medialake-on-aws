import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const toastMocks = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn() }));
vi.mock('@/shared/toast', () => ({ toast: toastMocks }));

import {
  RECONNECT_MAX_ATTEMPTS,
  useWebSocketNotifications,
} from '../hooks/useWebSocketNotifications';

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  static OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onclose: ((event: { wasClean: boolean }) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  sent: string[] = [];
  close = vi.fn(() => {
    this.readyState = 3;
  });

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

describe('useWebSocketNotifications ownership', () => {
  const originalWebSocket = globalThis.WebSocket;

  beforeEach(() => {
    MockWebSocket.instances = [];
    toastMocks.info.mockReset();
    toastMocks.error.mockReset();
    // @ts-expect-error controllable test double
    globalThis.WebSocket = MockWebSocket;
    vi.useFakeTimers();
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected;
  });

  it('keeps equivalent toast preferences live without reconnecting', async () => {
    const token = deferred<string>();
    const getAccessToken = vi.fn(() => token.promise);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const { rerender } = renderHook(
      ({ toastEnabled }) =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
          userId: 'u-1',
          toastPreferences: { toastEnabled, toastDisabledTypes: [] },
        }),
      { initialProps: { toastEnabled: true }, wrapper: wrapper(client) }
    );

    rerender({ toastEnabled: true });
    rerender({ toastEnabled: false });

    await act(async () => {
      token.resolve('token-abc');
      await token.promise;
    });

    expect(getAccessToken).toHaveBeenCalledOnce();
    expect(MockWebSocket.instances).toHaveLength(1);

    const socket = MockWebSocket.instances[0];
    await act(async () => {
      socket.readyState = MockWebSocket.OPEN;
      socket.onopen?.();
      socket.onmessage?.({
        data: JSON.stringify({
          type: 'notification',
          payload: {
            type: 'job_completed',
            priority: 'normal',
            title: 'Completed',
            body: 'Finished',
          },
        }),
      });
    });

    expect(toastMocks.info).not.toHaveBeenCalled();
    expect(toastMocks.error).not.toHaveBeenCalled();
  });

  it('cannot create a socket after cleanup wins a deferred token race', async () => {
    const token = deferred<string>();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken: () => token.promise,
          wsEndpoint: 'wss://example.test/dev',
        }),
      { wrapper: wrapper(client) }
    );

    unmount();
    await act(async () => {
      token.resolve('late-token');
      await token.promise;
    });

    expect(MockWebSocket.instances).toHaveLength(0);
  });

  it('invalidates deferred token work when the committed provider identity changes', async () => {
    const staleToken = deferred<string>();
    const firstProvider = vi.fn(() => staleToken.promise);
    const secondProvider = vi.fn(async () => 'current-token');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const { rerender } = renderHook(
      ({ getAccessToken }) =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
        }),
      { initialProps: { getAccessToken: firstProvider }, wrapper: wrapper(client) }
    );

    rerender({ getAccessToken: secondProvider });
    await act(async () => {
      await Promise.resolve();
    });

    expect(firstProvider).toHaveBeenCalledOnce();
    expect(secondProvider).toHaveBeenCalledOnce();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(MockWebSocket.instances[0].url).toContain('current-token');

    await act(async () => {
      staleToken.resolve('stale-token');
      await staleToken.promise;
    });

    expect(MockWebSocket.instances).toHaveLength(1);
  });

  it('reports disconnected after authentication is removed from a mounted owner', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const getAccessToken = vi.fn(async () => 'token-abc');
    const { rerender, result } = renderHook(
      ({ isAuthenticated }) =>
        useWebSocketNotifications({
          isAuthenticated,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
        }),
      { initialProps: { isAuthenticated: true }, wrapper: wrapper(client) }
    );

    await act(async () => {
      await Promise.resolve();
    });
    const socket = MockWebSocket.instances[0];
    await act(async () => {
      socket.readyState = MockWebSocket.OPEN;
      socket.onopen?.();
    });
    expect(result.current.connectionState).toBe('connected');

    rerender({ isAuthenticated: false });

    expect(socket.close).toHaveBeenCalledOnce();
    expect(result.current.connectionState).toBe('disconnected');
  });

  it('retires an established socket exactly once and ignores all of its later work', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries');
    const dispatchSpy = vi.spyOn(window, 'dispatchEvent');
    const getAccessToken = vi.fn(async () => 'token-abc');
    const { rerender, result, unmount } = renderHook(
      ({ userId }) =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
          userId,
        }),
      { initialProps: { userId: 'u-1' }, wrapper: wrapper(client) }
    );

    await act(async () => {
      await Promise.resolve();
    });
    const stale = MockWebSocket.instances[0];

    await act(async () => {
      stale.readyState = MockWebSocket.OPEN;
      stale.onopen?.();
    });
    const sentBeforeReplacement = [...stale.sent];
    dispatchSpy.mockClear();

    rerender({ userId: 'u-2' });
    await act(async () => {
      await Promise.resolve();
    });

    expect(stale.close).toHaveBeenCalledOnce();
    expect(MockWebSocket.instances).toHaveLength(2);
    expect(result.current.connectionState).toBe('connecting');
    expect((window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected).toBe(false);

    await act(async () => {
      stale.readyState = MockWebSocket.OPEN;
      stale.onopen?.();
      stale.onerror?.();
      stale.onmessage?.({
        data: JSON.stringify({
          type: 'notification',
          channels: ['toast', 'notification_center'],
          notification: {
            type: 'job_completed',
            priority: 'normal',
            title: 'Stale',
            body: 'Ignored',
          },
        }),
      });
      stale.onmessage?.({ data: JSON.stringify({ type: 'ThemeUpdated' }) });
      stale.onclose?.({ wasClean: false });
      await vi.advanceTimersByTimeAsync(60_000);
    });

    expect(stale.close).toHaveBeenCalledOnce();
    expect(stale.sent).toEqual(sentBeforeReplacement);
    expect(toastMocks.info).not.toHaveBeenCalled();
    expect(toastMocks.error).not.toHaveBeenCalled();
    expect(invalidateSpy).not.toHaveBeenCalled();
    expect(dispatchSpy.mock.calls.map(([event]) => event.type)).toEqual(['realtime-ws-close']);
    expect(MockWebSocket.instances).toHaveLength(2);
    expect(result.current.connectionState).toBe('connecting');
    expect((window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected).toBe(false);

    const replacement = MockWebSocket.instances[1];
    await act(async () => {
      replacement.readyState = MockWebSocket.OPEN;
      replacement.onopen?.();
    });
    expect(replacement.sent).toContain(
      JSON.stringify({ type: 'subscribe', channel: 'notifications:user:u-2' })
    );

    unmount();
    expect(replacement.close).toHaveBeenCalledOnce();
  });

  it('cancels an already scheduled reconnect when ownership changes', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const getAccessToken = vi.fn(async () => 'token-abc');
    const { rerender } = renderHook(
      ({ userId }) =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
          userId,
        }),
      { initialProps: { userId: 'u-1' }, wrapper: wrapper(client) }
    );

    await act(async () => {
      await Promise.resolve();
    });
    const stale = MockWebSocket.instances[0];
    await act(async () => {
      stale.readyState = MockWebSocket.OPEN;
      stale.onopen?.();
      stale.onclose?.({ wasClean: false });
    });

    rerender({ userId: 'u-2' });
    await act(async () => {
      await Promise.resolve();
    });
    expect(MockWebSocket.instances).toHaveLength(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });

    expect(MockWebSocket.instances).toHaveLength(2);
    expect(MockWebSocket.instances[1].url).toContain('token-abc');
  });

  it('does not schedule stale follow-on work after a synchronous close listener reconnects', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken: async () => 'token-abc',
          wsEndpoint: 'wss://example.test/dev',
        }),
      { wrapper: wrapper(client) }
    );

    await act(async () => {
      await Promise.resolve();
    });
    const socket = MockWebSocket.instances[0];
    await act(async () => {
      socket.readyState = MockWebSocket.OPEN;
      socket.onopen?.();
    });

    const reconnectOnClose = () => result.current.reconnect();
    window.addEventListener('realtime-ws-close', reconnectOnClose, { once: true });

    await act(async () => {
      socket.onclose?.({ wasClean: false });
      await Promise.resolve();
      await vi.advanceTimersByTimeAsync(60_000);
    });

    expect(MockWebSocket.instances).toHaveLength(2);
    expect(result.current.connectionState).toBe('connecting');
  });

  it('lets only the live generation create a socket across StrictMode-style remounts', async () => {
    const token = deferred<string>();
    const getAccessToken = vi.fn(() => token.promise);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const firstMount = renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
        }),
      { wrapper: wrapper(client) }
    );
    firstMount.unmount();

    renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
        }),
      { wrapper: wrapper(client) }
    );

    expect(getAccessToken).toHaveBeenCalledTimes(2);

    await act(async () => {
      token.resolve('token-abc');
      await token.promise;
    });

    expect(MockWebSocket.instances).toHaveLength(1);
  });
});

describe('useWebSocketNotifications identity and retry boundaries', () => {
  const originalWebSocket = globalThis.WebSocket;

  beforeEach(() => {
    MockWebSocket.instances = [];
    // @ts-expect-error controllable test double
    globalThis.WebSocket = MockWebSocket;
    vi.useFakeTimers();
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected;
  });

  it('replaces the owner for same-user tenant and auth-session changes', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const getAccessToken = vi.fn(async () => 'token');
    const { rerender } = renderHook(
      ({ tenantId, sessionGeneration }) =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
          userId: 'user-1',
          tenantId,
          sessionGeneration,
        }),
      {
        initialProps: { tenantId: 'tenant-1', sessionGeneration: 1 },
        wrapper: wrapper(client),
      }
    );
    await act(async () => {
      await Promise.resolve();
    });
    const first = MockWebSocket.instances[0];

    rerender({ tenantId: 'tenant-2', sessionGeneration: 1 });
    await act(async () => {
      await Promise.resolve();
    });
    expect(first.close).toHaveBeenCalledOnce();
    const second = MockWebSocket.instances[1];

    rerender({ tenantId: 'tenant-2', sessionGeneration: 2 });
    await act(async () => {
      await Promise.resolve();
    });
    expect(second.close).toHaveBeenCalledOnce();
    expect(MockWebSocket.instances).toHaveLength(3);
  });

  it('preserves existing endpoint parameters and URL-encodes the token', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken: async () => 'a+b c&d',
          wsEndpoint: 'wss://example.test/dev?stage=beta&token=old',
        }),
      { wrapper: wrapper(client) }
    );
    await act(async () => {
      await Promise.resolve();
    });

    const url = new URL(MockWebSocket.instances[0].url);
    expect(url.searchParams.get('stage')).toBe('beta');
    expect(url.searchParams.get('token')).toBe('a+b c&d');
    expect(url.searchParams.getAll('token')).toEqual(['a+b c&d']);
  });

  it('reaches the reconnect cap across unstable open-close handshakes', async () => {
    vi.spyOn(Math, 'random').mockReturnValue(1);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const getAccessToken = vi.fn(async () => 'token');
    const { result } = renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
        }),
      { wrapper: wrapper(client) }
    );
    await act(async () => {
      await Promise.resolve();
    });

    for (let attempt = 0; attempt <= RECONNECT_MAX_ATTEMPTS; attempt += 1) {
      const socket = MockWebSocket.instances[MockWebSocket.instances.length - 1]!;
      await act(async () => {
        socket.readyState = MockWebSocket.OPEN;
        socket.onopen?.();
        socket.onclose?.({ wasClean: false });
        await vi.advanceTimersByTimeAsync(30_000);
      });
    }

    const cappedSocketCount = MockWebSocket.instances.length;
    expect(cappedSocketCount).toBeGreaterThan(RECONNECT_MAX_ATTEMPTS);
    expect(result.current.connectionState).toBe('error');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(MockWebSocket.instances).toHaveLength(cappedSocketCount);
  });
});
