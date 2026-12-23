/**
 * `useReleaseFlag` reads one catalog flag through the OpenFeature React SDK. These tests
 * replace the catalog module with one that holds test flags, so they do not depend on the
 * real catalog; the real JSON and mirror never gain a test flag.
 */
import { renderHook } from '@testing-library/react';
import { OpenFeatureTestProvider } from '@openfeature/react-sdk';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../catalog', () => {
  const RELEASE_FLAGS = [
    { key: 'default-off', default: false, owner: 'o', removeBy: '2099-01-01', description: 'd' },
    { key: 'default-on', default: true, owner: 'o', removeBy: '2099-01-01', description: 'd' },
  ];
  return {
    RELEASE_FLAGS,
    releaseFlagDefault: (key: string) =>
      RELEASE_FLAGS.find((flag) => flag.key === key)?.default ?? false,
  };
});

import { useReleaseFlag } from '../useReleaseFlag';

type FlagKey = Parameters<typeof useReleaseFlag>[0];

function wrapperWith(flagValueMap: Record<string, boolean>) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <OpenFeatureTestProvider flagValueMap={flagValueMap}>{children}</OpenFeatureTestProvider>
    );
  };
}

describe('useReleaseFlag', () => {
  it('is true when the provider says on', async () => {
    const { result } = renderHook(() => useReleaseFlag('default-off' as FlagKey), {
      wrapper: wrapperWith({ 'default-off': true }),
    });
    expect(result.current).toBe(true);
  });

  it('is false when the provider says off, even if the catalog default is on', async () => {
    const { result } = renderHook(() => useReleaseFlag('default-on' as FlagKey), {
      wrapper: wrapperWith({ 'default-on': false }),
    });
    expect(result.current).toBe(false);
  });

  it('falls back to a catalog default of off when the provider has no value', () => {
    const { result } = renderHook(() => useReleaseFlag('default-off' as FlagKey), {
      wrapper: wrapperWith({}),
    });
    expect(result.current).toBe(false);
  });

  it('falls back to a catalog default of on when the provider has no value', () => {
    const { result } = renderHook(() => useReleaseFlag('default-on' as FlagKey), {
      wrapper: wrapperWith({}),
    });
    expect(result.current).toBe(true);
  });
});
