/**
 * The phone-width signal that keeps the secondary lane folded on small screens.
 *
 * `test/setup.ts` mocks `matchMedia` with `matches: false`, so each case here installs its
 * own answer for the narrow query.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';

import { NARROW_VIEWPORT_QUERY, useIsNarrowViewport } from '../useIsNarrowViewport';

const original = window.matchMedia;

function installMatchMedia(initial: boolean) {
  let matches = initial;
  const listeners = new Set<() => void>();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    get matches() {
      return query === NARROW_VIEWPORT_QUERY ? matches : false;
    },
    media: query,
    addEventListener: (_: string, cb: () => void) => listeners.add(cb),
    removeEventListener: (_: string, cb: () => void) => listeners.delete(cb),
  })) as unknown as typeof window.matchMedia;
  return {
    set(next: boolean) {
      matches = next;
      listeners.forEach((cb) => cb());
    },
  };
}

describe('useIsNarrowViewport', () => {
  afterEach(() => {
    window.matchMedia = original;
  });

  it('uses the same breakpoint as the TopBar mobile layout (below sm)', () => {
    expect(NARROW_VIEWPORT_QUERY).toBe('(max-width: 639px)');
  });

  it('reports a phone-width viewport and follows changes', () => {
    const mq = installMatchMedia(true);
    const { result } = renderHook(() => useIsNarrowViewport());
    expect(result.current).toBe(true);
    act(() => mq.set(false));
    expect(result.current).toBe(false);
  });

  it('reads as not narrow when matchMedia is unavailable', () => {
    // @ts-expect-error — simulating an environment without matchMedia
    window.matchMedia = undefined;
    const { result } = renderHook(() => useIsNarrowViewport());
    expect(result.current).toBe(false);
  });
});
