/**
 * Deployment-configurable UI debounce.
 *
 * The delay applied to inputs that drive a server fetch is a property of the
 * DEPLOYMENT, not of the component: how far the stack sits from its API and how
 * expensive its list queries are decide the right value. So it travels the same
 * route as `friendly_name` — deployment config → `ui.debounceMs` in
 * aws-exports.json, with a `VITE_UI_DEBOUNCE_MS` fallback for local dev.
 *
 * What these tests pin is the failure behaviour: a bad configured value must fall
 * through to the next source rather than reaching a search box, because a negative
 * delay never fires and a multi-second one reads as a broken input.
 */

import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { DEFAULT_UI_DEBOUNCE_MS, clearAwsConfigCache, parseUiDebounceMs } from '../awsConfig';

describe('parseUiDebounceMs', () => {
  it('accepts an in-range number', () => {
    expect(parseUiDebounceMs(0)).toBe(0);
    expect(parseUiDebounceMs(300)).toBe(300);
    expect(parseUiDebounceMs(5000)).toBe(5000);
  });

  it('accepts a numeric string, because the local-dev source is an env var', () => {
    expect(parseUiDebounceMs('450')).toBe(450);
    expect(parseUiDebounceMs('0')).toBe(0);
  });

  it('rounds a fractional value — setTimeout has no sub-millisecond meaning', () => {
    expect(parseUiDebounceMs(299.6)).toBe(300);
  });

  it('rejects a negative delay, which would never fire', () => {
    expect(parseUiDebounceMs(-1)).toBeNull();
    expect(parseUiDebounceMs('-250')).toBeNull();
  });

  it('rejects a delay past the cap, which reads as a hung input', () => {
    expect(parseUiDebounceMs(5001)).toBeNull();
    expect(parseUiDebounceMs(60_000)).toBeNull();
  });

  it('rejects non-numeric and absent values', () => {
    for (const bad of ['', '   abc', 'fast', null, undefined, NaN, Infinity, {}, []]) {
      expect(parseUiDebounceMs(bad)).toBeNull();
    }
  });

  it('rejects a whitespace-only value rather than reading it as zero', () => {
    // `Number('   ')` is 0, which is a VALID setting meaning "don't debounce" — so
    // an env var set to spaces would silently disable every search box in the app
    // instead of falling back to the default.
    for (const blank of [' ', '   ', '\t', '\n', ' \t\n ']) {
      expect(parseUiDebounceMs(blank)).toBeNull();
    }
    // Still accepted when it is genuinely zero, padded or not.
    expect(parseUiDebounceMs('0')).toBe(0);
    expect(parseUiDebounceMs(' 0 ')).toBe(0);
  });

  it('treats 0 as a real setting, not as absent', () => {
    // "don't debounce" has to survive the falsy check a `||` chain would apply.
    expect(parseUiDebounceMs(0)).toBe(0);
    expect(parseUiDebounceMs(0)).not.toBeNull();
  });
});

describe('DEFAULT_UI_DEBOUNCE_MS', () => {
  beforeEach(() => {
    clearAwsConfigCache();
  });

  it('is the value the search boxes were hardcoded to before this was configurable', () => {
    // An unconfigured deployment must behave exactly as it did before.
    expect(DEFAULT_UI_DEBOUNCE_MS).toBe(300);
  });
});

describe('useDebouncedValue honours the configured delay', () => {
  beforeEach(() => {
    clearAwsConfigCache();
    vi.useRealTimers();
  });

  it('defaults to the config value when the caller passes no delay', async () => {
    vi.useFakeTimers();
    const { result, rerender } = renderHook(({ v }) => useDebouncedValue(v), {
      initialProps: { v: 'a' },
    });
    rerender({ v: 'b' });
    expect(result.current).toBe('a'); // still debouncing

    await act(async () => {
      vi.advanceTimersByTime(DEFAULT_UI_DEBOUNCE_MS);
    });
    expect(result.current).toBe('b');
  });

  it('passes the value straight through when the delay is 0', () => {
    // A deployment can legitimately turn debouncing off. That must be a real
    // passthrough, not a 0ms timer — a deferred update still loses the last
    // keystroke of a fast typist.
    const { result, rerender } = renderHook(({ v }) => useDebouncedValue(v, 0), {
      initialProps: { v: 'a' },
    });
    rerender({ v: 'b' });
    expect(result.current).toBe('b');
  });

  it('lets a caller override the config for one input', async () => {
    vi.useFakeTimers();
    const { result, rerender } = renderHook(({ v }) => useDebouncedValue(v, 1000), {
      initialProps: { v: 'a' },
    });
    rerender({ v: 'b' });

    await act(async () => {
      vi.advanceTimersByTime(DEFAULT_UI_DEBOUNCE_MS);
    });
    expect(result.current).toBe('a'); // the 300ms default would have fired by now

    await act(async () => {
      vi.advanceTimersByTime(1000 - DEFAULT_UI_DEBOUNCE_MS);
    });
    expect(result.current).toBe('b');
  });
});
