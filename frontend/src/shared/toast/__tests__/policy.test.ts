/**
 * Shared toast policy tests.
 *
 * Pins the org-standard behavior: per-severity durations, error/loading
 * persistent + close-by-default, and the dedupe window.
 */
import { describe, it, expect } from 'vitest';
import {
  DURATION,
  MAX_VISIBLE,
  POSITION,
  DEDUPE_WINDOW_MS,
  resolveDuration,
  shouldShowClose,
} from '../policy';

describe('toast policy', () => {
  it('uses accessibility-baseline durations per severity', () => {
    expect(DURATION.success).toBe(5000);
    expect(DURATION.info).toBe(6000);
    expect(DURATION.warning).toBe(8000);
    expect(DURATION.error).toBe(Number.POSITIVE_INFINITY); // persistent
    expect(DURATION.loading).toBe(Number.POSITIVE_INFINITY);
    // Never under the 5s accessibility floor for auto-dismissing severities.
    expect(DURATION.success).toBeGreaterThanOrEqual(5000);
  });

  it('caps visible toasts and standardizes placement', () => {
    expect(MAX_VISIBLE).toBe(3);
    expect(POSITION).toBe('top-right');
    expect(DEDUPE_WINDOW_MS).toBeGreaterThanOrEqual(2000);
    expect(DEDUPE_WINDOW_MS).toBeLessThanOrEqual(5000);
  });

  describe('resolveDuration', () => {
    it('honors an explicit duration override', () => {
      expect(resolveDuration('success', { duration: 1234 })).toBe(1234);
    });
    it('persistent overrides everything', () => {
      expect(resolveDuration('success', { persistent: true })).toBe(Number.POSITIVE_INFINITY);
      expect(resolveDuration('info', { duration: 1000, persistent: true })).toBe(
        Number.POSITIVE_INFINITY
      );
    });
    it('falls back to the severity default', () => {
      expect(resolveDuration('warning')).toBe(8000);
      expect(resolveDuration('error')).toBe(Number.POSITIVE_INFINITY);
    });
  });

  describe('shouldShowClose', () => {
    it('shows close for persistent-by-default severities', () => {
      expect(shouldShowClose('error')).toBe(true);
      expect(shouldShowClose('loading')).toBe(true);
    });
    it('shows close whenever the effective duration is infinite', () => {
      expect(shouldShowClose('success', { persistent: true })).toBe(true);
    });
    it('respects an explicit closable override', () => {
      expect(shouldShowClose('error', { closable: false })).toBe(false);
      expect(shouldShowClose('success', { closable: true })).toBe(true);
    });
    it('shows a close control on every toast by default (incl. auto-dismiss)', () => {
      expect(shouldShowClose('success')).toBe(true);
      expect(shouldShowClose('info')).toBe(true);
      expect(shouldShowClose('warning')).toBe(true);
    });
  });
});
