/**
 * Retention policy for per-session runtimes.
 *
 * The rule that matters most: a session with a run in flight is never evicted,
 * because evicting it unmounts its runtime and loses the streaming answer —
 * which is the bug per-session isolation exists to fix.
 */
import { describe, it, expect } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useLiveSessions, MAX_WARM_SESSIONS } from '../useLiveSessions';

describe('useLiveSessions', () => {
  it('keeps no sessions live before a conversation is selected', () => {
    const { result } = renderHook(() => useLiveSessions(null));
    expect(result.current.liveSessionIds).toEqual([]);
  });

  it('keeps the active session live', () => {
    const { result } = renderHook(() => useLiveSessions('a'));
    expect(result.current.liveSessionIds).toEqual(['a']);
  });

  it('keeps a previously viewed session warm after switching away', () => {
    const { result, rerender } = renderHook(({ id }) => useLiveSessions(id), {
      initialProps: { id: 'a' as string | null },
    });
    rerender({ id: 'b' });
    // Both live: 'b' is on screen, 'a' is warm so switching back is instant and
    // does not discard its local state.
    expect([...result.current.liveSessionIds].sort()).toEqual(['a', 'b']);
  });

  it('evicts the least recently viewed session past the warm cap', () => {
    const { result, rerender } = renderHook(({ id }) => useLiveSessions(id), {
      initialProps: { id: 's0' as string | null },
    });
    // Visit one more session than the cap allows.
    for (let i = 1; i <= MAX_WARM_SESSIONS; i++) rerender({ id: `s${i}` });

    const live = result.current.liveSessionIds;
    expect(live).toHaveLength(MAX_WARM_SESSIONS);
    expect(live).toContain(`s${MAX_WARM_SESSIONS}`); // active
    expect(live).not.toContain('s0'); // least recently viewed
  });

  it('never evicts a session with a run in flight, even past the cap', () => {
    const { result, rerender } = renderHook(({ id }) => useLiveSessions(id), {
      initialProps: { id: 'streaming' as string | null },
    });
    act(() => result.current.setSessionRunning('streaming', true));

    // Visit enough other sessions that 'streaming' would fall out of the warm
    // set on recency alone.
    for (let i = 0; i <= MAX_WARM_SESSIONS + 2; i++) rerender({ id: `other${i}` });

    expect(result.current.liveSessionIds).toContain('streaming');
  });

  it('exceeds the warm cap when several sessions are streaming at once', () => {
    const { result } = renderHook(() => useLiveSessions('active'));
    act(() => {
      for (let i = 0; i < MAX_WARM_SESSIONS + 3; i++) {
        result.current.setSessionRunning(`run${i}`, true);
      }
    });

    const live = result.current.liveSessionIds;
    expect(live.length).toBeGreaterThan(MAX_WARM_SESSIONS);
    expect(live).toContain('active');
    for (let i = 0; i < MAX_WARM_SESSIONS + 3; i++) expect(live).toContain(`run${i}`);
  });

  it('lets a finished session be evicted again', () => {
    const { result, rerender } = renderHook(({ id }) => useLiveSessions(id), {
      initialProps: { id: 'streaming' as string | null },
    });
    act(() => result.current.setSessionRunning('streaming', true));
    for (let i = 0; i <= MAX_WARM_SESSIONS + 2; i++) rerender({ id: `other${i}` });
    expect(result.current.liveSessionIds).toContain('streaming');

    act(() => result.current.setSessionRunning('streaming', false));

    expect(result.current.liveSessionIds).not.toContain('streaming');
    expect(result.current.liveSessionIds).toHaveLength(MAX_WARM_SESSIONS);
  });

  it('does not duplicate a session that is both active and streaming', () => {
    const { result } = renderHook(() => useLiveSessions('a'));
    act(() => result.current.setSessionRunning('a', true));
    expect(result.current.liveSessionIds).toEqual(['a']);
  });

  it('keeps the active session first in the warm order after returning to it', () => {
    const { result, rerender } = renderHook(({ id }) => useLiveSessions(id), {
      initialProps: { id: 'a' as string | null },
    });
    rerender({ id: 'b' });
    rerender({ id: 'a' });
    // Returning to 'a' must not evict it, and 'b' stays warm.
    expect([...result.current.liveSessionIds].sort()).toEqual(['a', 'b']);
  });
});
