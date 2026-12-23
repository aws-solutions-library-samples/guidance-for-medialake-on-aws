/**
 * A listen-only surface must keep up where the socket never connects.
 *
 * A private deployment has no WebSocket endpoint the browser can reach, so no
 * frame and no open event ever arrive. Surfaces that only listened (comments,
 * collections, asset status, the run chain, dashboards) then showed nothing new
 * until a reload. With `pollWhileDegradedMs` the hook calls the surface's resync
 * handler on a timer for as long as the socket is not delivering.
 */

import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DEGRADED_POLL_MS, useRealtimeChannel } from '../useRealtimeChannel';

type LiveWindow = { __realtimeWsConnected?: boolean };

function setVisibility(state: 'visible' | 'hidden'): void {
  Object.defineProperty(document, 'visibilityState', { value: state, configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('useRealtimeChannel polling fallback', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    (window as LiveWindow).__realtimeWsConnected = false;
    setVisibility('visible');
  });

  afterEach(() => {
    vi.useRealTimers();
    (window as LiveWindow).__realtimeWsConnected = false;
  });

  it('calls the resync handler on a timer while the socket never connects', () => {
    const onResubscribe = vi.fn();
    renderHook(() =>
      useRealtimeChannel('poll:never-connects', {
        onMessage: vi.fn(),
        messageTypes: ['x'],
        onResubscribe,
        pollWhileDegradedMs: DEGRADED_POLL_MS,
      })
    );

    expect(onResubscribe).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(DEGRADED_POLL_MS * 3));
    expect(onResubscribe).toHaveBeenCalledTimes(3);
  });

  it('does not poll unless asked to', () => {
    const onResubscribe = vi.fn();
    renderHook(() =>
      useRealtimeChannel('poll:not-asked', {
        onMessage: vi.fn(),
        messageTypes: ['x'],
        onResubscribe,
      })
    );

    act(() => vi.advanceTimersByTime(DEGRADED_POLL_MS * 3));
    expect(onResubscribe).not.toHaveBeenCalled();
  });

  it('stops polling once the socket is live and resumes when it drops', () => {
    const onResubscribe = vi.fn();
    renderHook(() =>
      useRealtimeChannel('poll:live-then-lost', {
        onMessage: vi.fn(),
        messageTypes: ['x'],
        onResubscribe,
        pollWhileDegradedMs: DEGRADED_POLL_MS,
      })
    );

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    onResubscribe.mockClear(); // the open itself resyncs once
    act(() => vi.advanceTimersByTime(DEGRADED_POLL_MS * 3));
    expect(onResubscribe).not.toHaveBeenCalled();

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-close'));
    });
    act(() => vi.advanceTimersByTime(DEGRADED_POLL_MS * 2));
    expect(onResubscribe).toHaveBeenCalledTimes(2);
  });

  it('skips a hidden tab and catches up when it is shown again', () => {
    const onResubscribe = vi.fn();
    renderHook(() =>
      useRealtimeChannel('poll:hidden-tab', {
        onMessage: vi.fn(),
        messageTypes: ['x'],
        onResubscribe,
        pollWhileDegradedMs: DEGRADED_POLL_MS,
      })
    );

    act(() => setVisibility('hidden'));
    act(() => vi.advanceTimersByTime(DEGRADED_POLL_MS * 3));
    expect(onResubscribe).not.toHaveBeenCalled();

    act(() => setVisibility('visible'));
    expect(onResubscribe).toHaveBeenCalledTimes(1);
  });

  it('stays idle without a channel', () => {
    const onResubscribe = vi.fn();
    renderHook(() =>
      useRealtimeChannel(null, {
        onMessage: vi.fn(),
        messageTypes: ['x'],
        onResubscribe,
        pollWhileDegradedMs: DEGRADED_POLL_MS,
      })
    );

    act(() => vi.advanceTimersByTime(DEGRADED_POLL_MS * 3));
    expect(onResubscribe).not.toHaveBeenCalled();
  });
});
