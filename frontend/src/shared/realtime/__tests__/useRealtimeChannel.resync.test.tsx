/**
 * useRealtimeChannel — `onResubscribe` is for frames MISSED, not for mounting.
 *
 * Found live (test deployment, query-cache trace): every mount of an asset grid while the
 * shell socket was already connected ran `onResubscribe`, because the
 * "already connected" mount path reused the reconnect handler. For
 * `useAssetStatusLive` that invalidated every `['assets', …]` query — the list
 * fetched on mount was cancelled and fetched again, and a revisit within
 * `staleTime` refetched instead of using the cache. Every other consumer
 * (execution lists, comments, connector queues, run groups) paid the same
 * mount-time refetch.
 */
import { StrictMode } from 'react';
import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useRealtimeChannel } from '../useRealtimeChannel';

function Probe({ channel, onResubscribe }: { channel: string; onResubscribe: () => void }) {
  useRealtimeChannel(channel, { messageTypes: ['x'], onMessage: () => {}, onResubscribe });
  return null;
}

describe('useRealtimeChannel resync', () => {
  beforeEach(() => {
    (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected = true;
  });
  afterEach(() => {
    delete (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected;
  });

  it('does not resync when mounting onto an already-connected socket', () => {
    const onResubscribe = vi.fn();
    render(<Probe channel="assets:tenant:t1" onResubscribe={onResubscribe} />);
    expect(onResubscribe).not.toHaveBeenCalled();
  });

  it('resyncs once when the socket reconnects', () => {
    const onResubscribe = vi.fn();
    // Channels are module state: a name no other test has released, so the
    // only resync source here is the reconnect.
    render(<Probe channel="assets:tenant:reconnect" onResubscribe={onResubscribe} />);
    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-close'));
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    expect(onResubscribe).toHaveBeenCalledTimes(1);
  });

  it('resyncs when a channel is re-acquired after nobody listened to it', async () => {
    // The server drops the subscription when the LAST hook leaves; frames in the
    // gap are never delivered, and a cached list (staleTime 5 min) would show
    // stale statuses on return. Review of the first fix: it dropped this resync.
    const first = vi.fn();
    const view = render(<Probe channel="assets:tenant:gap" onResubscribe={first} />);
    view.unmount();
    // The server unsubscribe (and with it the gap) happens after the grace period.
    await new Promise((r) => setTimeout(r, 1700));
    const second = vi.fn();
    render(<Probe channel="assets:tenant:gap" onResubscribe={second} />);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });

  it('does not treat StrictMode’s synchronous remount as a gap', () => {
    const onResubscribe = vi.fn();
    render(
      <StrictMode>
        <Probe channel="assets:tenant:strict" onResubscribe={onResubscribe} />
      </StrictMode>
    );
    expect(onResubscribe).not.toHaveBeenCalled();
  });

  it('does not resync when another hook kept the channel alive', async () => {
    const keeper = vi.fn();
    render(<Probe channel="assets:tenant:kept" onResubscribe={keeper} />);
    const a = vi.fn();
    const viewA = render(<Probe channel="assets:tenant:kept" onResubscribe={a} />);
    viewA.unmount();
    await new Promise((r) => setTimeout(r, 1700));
    const b = vi.fn();
    render(<Probe channel="assets:tenant:kept" onResubscribe={b} />);
    expect(keeper).not.toHaveBeenCalled();
    expect(a).not.toHaveBeenCalled();
    expect(b).not.toHaveBeenCalled();
  });

  it('still subscribes on mount when already connected', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);
    try {
      render(<Probe channel="assets:tenant:t2" onResubscribe={() => {}} />);
      expect(sent).toContainEqual({ type: 'subscribe', channel: 'assets:tenant:t2' });
    } finally {
      window.removeEventListener('realtime-ws-send', onSend);
    }
  });

  describe('server-side unsubscribe', () => {
    // The server handles each WS frame in its own Lambda invocation, so an
    // `unsubscribe` immediately followed by `subscribe` can complete in either
    // order. Found live (test deployment): navigating dashboard → executions hub swapped
    // one executions:tenant subscriber for another in one commit, sent
    // unsubscribe+subscribe in the same millisecond, and the hub then received
    // no execution frames for the rest of the session.
    let sent: Array<{ type: string; channel: string }>;
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    beforeEach(() => {
      sent = [];
      window.addEventListener('realtime-ws-send', onSend);
    });
    afterEach(() => window.removeEventListener('realtime-ws-send', onSend));

    function Swap({ which }: { which: 'a' | 'b' }) {
      // Two different components on one channel: React unmounts one and mounts
      // the other in the same commit, as a route change does.
      return which === 'a' ? (
        <Probe key="a" channel="executions:tenant:swap" onResubscribe={() => {}} />
      ) : (
        <Probe key="b" channel="executions:tenant:swap" onResubscribe={() => {}} />
      );
    }

    it('does not unsubscribe when another subscriber takes over in the same commit', async () => {
      vi.useFakeTimers();
      try {
        const view = render(<Swap which="a" />);
        act(() => view.rerender(<Swap which="b" />));
        await act(async () => {
          vi.advanceTimersByTime(5000);
        });
        expect(
          sent.filter((f) => f.type === 'unsubscribe' && f.channel === 'executions:tenant:swap')
        ).toEqual([]);
      } finally {
        vi.useRealTimers();
      }
    });

    it('still unsubscribes once the last subscriber is really gone', async () => {
      vi.useFakeTimers();
      try {
        const view = render(<Probe channel="executions:tenant:leave" onResubscribe={() => {}} />);
        view.unmount();
        await act(async () => {
          vi.advanceTimersByTime(5000);
        });
        expect(
          sent.filter((f) => f.type === 'unsubscribe' && f.channel === 'executions:tenant:leave')
        ).toHaveLength(1);
      } finally {
        vi.useRealTimers();
      }
    });
  });
});
