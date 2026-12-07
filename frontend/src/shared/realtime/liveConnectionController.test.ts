/**
 * Tests for the client-side live resilience state machine.
 */
import { describe, it, expect } from 'vitest';
import {
  initialLiveState,
  liveReducer,
  reconnectDelayMs,
  type LiveState,
} from './liveConnectionController';

describe('liveReducer', () => {
  it('starts connecting and refetching (never blocks on the socket)', () => {
    expect(initialLiveState.status).toBe('connecting');
    expect(initialLiveState.refetching).toBe(true);
  });

  it('stops refetch fallback once the socket is live', () => {
    const s = liveReducer(initialLiveState, { type: 'connected' });
    expect(s.status).toBe('live');
    expect(s.refetching).toBe(false);
    expect(s.showPausedIndicator).toBe(false);
    expect(s.attempts).toBe(0);
  });

  it('degrades to refetch + paused indicator on disconnect', () => {
    const live = liveReducer(initialLiveState, { type: 'connected' });
    const dropped = liveReducer(live, { type: 'disconnected' });
    expect(dropped.status).toBe('paused');
    expect(dropped.refetching).toBe(true); // periodic refetch fallback
    expect(dropped.showPausedIndicator).toBe(true); // "live paused — retrying"
  });

  it('counts reconnect attempts for backoff', () => {
    let s: LiveState = liveReducer(initialLiveState, { type: 'connected' });
    s = liveReducer(s, { type: 'disconnected' });
    s = liveReducer(s, { type: 'reconnect_attempt' });
    s = liveReducer(s, { type: 'reconnect_attempt' });
    expect(s.status).toBe('reconnecting');
    expect(s.attempts).toBe(2);
  });

  it('resets to live and clears indicators on reconnect', () => {
    let s: LiveState = liveReducer(initialLiveState, { type: 'disconnected' });
    s = liveReducer(s, { type: 'reconnect_attempt' });
    s = liveReducer(s, { type: 'connected' });
    expect(s.status).toBe('live');
    expect(s.attempts).toBe(0);
    expect(s.showPausedIndicator).toBe(false);
  });

  it('resync clears the refetch fallback while connecting or live', () => {
    // Mount-before-open: frames flowing while still 'connecting' stop polling.
    let s: LiveState = liveReducer(initialLiveState, { type: 'resynced' });
    expect(s.refetching).toBe(false);

    s = liveReducer(initialLiveState, { type: 'connected' });
    s = liveReducer(s, { type: 'resynced' });
    expect(s.refetching).toBe(false);
    expect(s.showPausedIndicator).toBe(false);
  });

  it('preserves degraded state when a stale frame arrives after close', () => {
    // A queued inbound frame delivered post-disconnect must NOT disable the
    // refetch fallback or hide the paused affordance — only 'connected' may.
    let s: LiveState = liveReducer(initialLiveState, { type: 'connected' });
    s = liveReducer(s, { type: 'disconnected' });
    s = liveReducer(s, { type: 'resynced' });
    expect(s.status).toBe('paused');
    expect(s.refetching).toBe(true);
    expect(s.showPausedIndicator).toBe(true);
  });

  it('preserves degraded state when a stale frame arrives while reconnecting', () => {
    let s: LiveState = liveReducer(initialLiveState, { type: 'connected' });
    s = liveReducer(s, { type: 'disconnected' });
    s = liveReducer(s, { type: 'reconnect_attempt' });
    s = liveReducer(s, { type: 'resynced' });
    expect(s.status).toBe('reconnecting');
    expect(s.refetching).toBe(true);
    expect(s.showPausedIndicator).toBe(true);
  });
});

describe('reconnectDelayMs', () => {
  it('backs off exponentially from the base', () => {
    expect(reconnectDelayMs(1)).toBe(1000);
    expect(reconnectDelayMs(2)).toBe(2000);
    expect(reconnectDelayMs(3)).toBe(4000);
  });

  it('caps the delay', () => {
    expect(reconnectDelayMs(20, { capMs: 30_000 })).toBe(30_000);
  });

  it('handles attempt 0 safely', () => {
    expect(reconnectDelayMs(0)).toBe(1000);
  });
});
