/**
 * WebSocket reconnect cap + jitter tests.
 *
 * Regression for the notifications WS 502 storm: a permanently failing handshake
 * must NOT reconnect forever. After RECONNECT_MAX_ATTEMPTS the hook gives up
 * (getReconnectDelay returns null), and jitter keeps retries from synchronizing
 * into a thundering herd against an already-broken endpoint.
 */
import { describe, it, expect } from 'vitest';
import {
  applyJitter,
  getReconnectDelay,
  calculateReconnectDelay,
  RECONNECT_MAX_ATTEMPTS,
} from '../hooks/useWebSocketNotifications';

describe('getReconnectDelay', () => {
  it('returns a positive delay while under the attempt cap', () => {
    expect(RECONNECT_MAX_ATTEMPTS).toBeGreaterThan(0);
    for (let attempt = 0; attempt < RECONNECT_MAX_ATTEMPTS; attempt++) {
      const delay = getReconnectDelay(attempt);
      expect(delay).not.toBeNull();
      expect(delay as number).toBeGreaterThan(0);
    }
  });

  it('returns null once the attempt cap is reached (gives up — no infinite storm)', () => {
    expect(getReconnectDelay(RECONNECT_MAX_ATTEMPTS)).toBeNull();
    expect(getReconnectDelay(RECONNECT_MAX_ATTEMPTS + 5)).toBeNull();
  });
});

describe('applyJitter', () => {
  it('never exceeds base and never drops below (1 - ratio) * base', () => {
    const base = 8000;
    const ratio = 0.5;
    for (let i = 0; i < 200; i++) {
      const jittered = applyJitter(base, ratio);
      expect(jittered).toBeLessThanOrEqual(base);
      expect(jittered).toBeGreaterThanOrEqual(base * (1 - ratio));
    }
  });

  it('keeps the jittered delay within the capped base across all attempts', () => {
    expect(RECONNECT_MAX_ATTEMPTS).toBeGreaterThan(0);
    for (let attempt = 0; attempt < RECONNECT_MAX_ATTEMPTS; attempt++) {
      const base = calculateReconnectDelay(attempt);
      expect(applyJitter(base)).toBeLessThanOrEqual(base);
    }
  });
});
