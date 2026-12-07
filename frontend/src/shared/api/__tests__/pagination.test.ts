/**
 * Canonical page-size values.
 *
 * These are pinned because they are a contract in two directions: the UI offers
 * them in a picker, and the API clamps `pageSize` at 100 — offering a larger
 * value would silently under-deliver.
 */

import { describe, it, expect } from 'vitest';
import {
  PAGE_SIZE_OPTIONS,
  DEFAULT_INFINITE_PAGE_SIZE,
  MAX_PAGE_SIZE,
  isPageSizeOption,
  coercePageSize,
} from '../pagination';

describe('PAGE_SIZE_OPTIONS', () => {
  it('is exactly 25, 50, 75, 100 in ascending order', () => {
    expect(PAGE_SIZE_OPTIONS).toEqual([25, 50, 75, 100]);
  });

  it('never exceeds the API cap', () => {
    // The assets list handler does min(pageSize, 100); a larger option would
    // be clamped server-side and quietly return fewer items than requested.
    expect(Math.max(...PAGE_SIZE_OPTIONS)).toBe(100);
    expect(MAX_PAGE_SIZE).toBe(100);
  });
});

describe('DEFAULT_INFINITE_PAGE_SIZE', () => {
  it('is 50 and is a selectable option', () => {
    expect(DEFAULT_INFINITE_PAGE_SIZE).toBe(50);
    expect(isPageSizeOption(DEFAULT_INFINITE_PAGE_SIZE)).toBe(true);
  });
});

describe('isPageSizeOption', () => {
  it.each(PAGE_SIZE_OPTIONS)('accepts %i', (size) => {
    expect(isPageSizeOption(size)).toBe(true);
  });

  it.each([24, 20, 0, -50, 101, 1000, NaN, Infinity])('rejects %s', (value) => {
    expect(isPageSizeOption(value)).toBe(false);
  });

  it.each([null, undefined, '50', {}, [], true])('rejects non-numeric %s', (value) => {
    expect(isPageSizeOption(value)).toBe(false);
  });
});

describe('coercePageSize', () => {
  it('passes valid options through unchanged', () => {
    for (const size of PAGE_SIZE_OPTIONS) {
      expect(coercePageSize(size)).toBe(size);
    }
  });

  it('falls back to the default for junk', () => {
    for (const value of [null, undefined, 'fifty', {}, NaN, 0, -10]) {
      expect(coercePageSize(value)).toBe(DEFAULT_INFINITE_PAGE_SIZE);
    }
  });

  it('snaps a legacy persisted value to the nearest option', () => {
    expect(coercePageSize(24)).toBe(25); // the previous assets default
    expect(coercePageSize(20)).toBe(25); // the previous factory default
    expect(coercePageSize(60)).toBe(50);
    expect(coercePageSize(70)).toBe(75);
    expect(coercePageSize(90)).toBe(100);
  });

  it('clamps an over-large value to the maximum option', () => {
    expect(coercePageSize(500)).toBe(100);
  });

  it('always returns a selectable option', () => {
    for (const value of [1, 24, 37, 63, 88, 250, 10_000]) {
      expect(isPageSizeOption(coercePageSize(value))).toBe(true);
    }
  });
});
