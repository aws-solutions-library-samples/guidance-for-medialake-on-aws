/**
 * Shared-channel lifetime — one surface leaving must not silence another.
 *
 * The server holds a single subscription per (connection, channel) and an
 * `unsubscribe` frame drops it. Two hooks on the same channel are routine (the
 * dashboard's workflow widget plus its expanded copy in the modal both call
 * `useExecutionWebSocket()` → `executions:tenant:<id>`). Before the fix, closing
 * the modal sent `unsubscribe`, and the widget still on screen reported "live"
 * while never receiving another frame.
 */

import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useRealtimeChannel } from '../useRealtimeChannel';

type Frame = { type: 'subscribe' | 'unsubscribe'; channel: string };

let sent: Frame[];
const onSend = (e: Event) => sent.push((e as CustomEvent<Frame>).detail);

beforeEach(() => {
  // The last release becomes a server unsubscribe after a grace period
  // (UNSUBSCRIBE_GRACE_MS); `settle()` runs it out.
  vi.useFakeTimers();
  sent = [];
  window.addEventListener('realtime-ws-send', onSend);
  (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected = true;
});

afterEach(() => {
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
  window.removeEventListener('realtime-ws-send', onSend);
  delete (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected;
});

const CHANNEL = 'executions:tenant:t-1';
const options = { onMessage: vi.fn(), messageTypes: ['execution.status'] };

function settle(): void {
  act(() => {
    vi.advanceTimersByTime(5000);
  });
}

function unsubscribes(): number {
  return sent.filter((f) => f.type === 'unsubscribe' && f.channel === CHANNEL).length;
}

describe('useRealtimeChannel shared-channel lifetime', () => {
  it('keeps the subscription while any hook on the channel is still mounted', () => {
    const first = renderHook(() => useRealtimeChannel(CHANNEL, options));
    const second = renderHook(() => useRealtimeChannel(CHANNEL, options));
    expect(sent.some((f) => f.type === 'subscribe' && f.channel === CHANNEL)).toBe(true);

    second.unmount();

    settle();
    expect(unsubscribes()).toBe(0);

    // The remaining hook still receives frames.
    window.dispatchEvent(
      new CustomEvent('theme-ws-message', {
        detail: { type: 'execution.status', channel: CHANNEL },
      })
    );
    expect(options.onMessage).toHaveBeenCalledTimes(1);

    first.unmount();

    settle();
    expect(unsubscribes()).toBe(1);
  });

  it('does not let one channel keep another alive', () => {
    const a = renderHook(() => useRealtimeChannel('comments:asset:a', options));
    renderHook(() => useRealtimeChannel('comments:asset:b', options));

    a.unmount();

    settle();
    expect(sent.filter((f) => f.type === 'unsubscribe').map((f) => f.channel)).toEqual([
      'comments:asset:a',
    ]);
  });

  it('re-subscribes after the channel was fully released and mounted again', () => {
    const hook = renderHook(() => useRealtimeChannel(CHANNEL, options));
    hook.unmount();
    settle();
    expect(unsubscribes()).toBe(1);

    sent = [];
    const again = renderHook(() => useRealtimeChannel(CHANNEL, options));
    expect(sent.some((f) => f.type === 'subscribe' && f.channel === CHANNEL)).toBe(true);
    again.unmount();
    settle();
    expect(unsubscribes()).toBe(1);
  });
});
