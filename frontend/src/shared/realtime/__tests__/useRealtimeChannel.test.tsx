/**
 * A mounted hook must only see frames for ITS channel.
 *
 * Every inbound `theme-ws-message` frame is dispatched to every mounted hook,
 * and each hook used to forward any frame whose `type` it cared about. With two
 * hooks on different subjects of the same domain mounted at once (navigating
 * between assets while the previous CommentsPanel is still mounted), a comment
 * for subject A was appended to subject B's cache. The server now stamps
 * `channel` on every frame and the hook drops frames for other channels.
 */

import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useRealtimeChannel } from '../useRealtimeChannel';

function emit(frame: Record<string, unknown>): void {
  window.dispatchEvent(new CustomEvent('theme-ws-message', { detail: frame }));
}

describe('useRealtimeChannel channel filter', () => {
  it('delivers only the frames stamped with its own channel', () => {
    const onA = vi.fn();
    const onB = vi.fn();
    renderHook(() =>
      useRealtimeChannel('comments:asset:a', { onMessage: onA, messageTypes: ['comment.created'] })
    );
    renderHook(() =>
      useRealtimeChannel('comments:asset:b', { onMessage: onB, messageTypes: ['comment.created'] })
    );

    emit({ type: 'comment.created', channel: 'comments:asset:a', commentId: 'c1' });

    expect(onA).toHaveBeenCalledTimes(1);
    expect(onB).not.toHaveBeenCalled();
  });

  it('still filters by type', () => {
    const onMessage = vi.fn();
    renderHook(() =>
      useRealtimeChannel('comments:asset:a', { onMessage, messageTypes: ['comment.created'] })
    );

    emit({ type: 'comment.deleted', channel: 'comments:asset:a', commentId: 'c1' });

    expect(onMessage).not.toHaveBeenCalled();
  });

  it('passes through a frame with no channel (older server)', () => {
    const onMessage = vi.fn();
    renderHook(() =>
      useRealtimeChannel('comments:asset:a', { onMessage, messageTypes: ['comment.created'] })
    );

    emit({ type: 'comment.created', commentId: 'c1' });

    expect(onMessage).toHaveBeenCalledTimes(1);
  });
});
