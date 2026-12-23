/**
 * The SDK's preference hooks take one argument and bind the Space id themselves, so a Space
 * cannot read or write another Space's items.
 */
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { SpaceContext, type SpaceContextValue } from '@/features/spaces/context';

const stored = vi.hoisted(() => ({
  useSpacePreference: vi.fn(() => ({ value: 'x' })),
  useSpacePreferences: vi.fn(() => ({ items: [] })),
}));
vi.mock('@/features/spaces/preferences', () => stored);

import {
  useSpacePreference,
  useSpacePreferences,
  useSpace,
  useSpaceTitle,
} from '@medialake/spaces-sdk/shell';
import { spaceTitleOf } from '@/features/spaces/placeTitle';

const space = (id: string): SpaceContextValue => ({
  id,
  manifest: { id } as SpaceContextValue['manifest'],
  subpath: '',
  missingScopes: ['assets:read'],
  navigate: () => {},
});

const inSpace = (id: string) =>
  function Wrapper({ children }: { children: ReactNode }) {
    return <SpaceContext.Provider value={space(id)}>{children}</SpaceContext.Provider>;
  };

describe('SDK preference hooks bind the Space id', () => {
  it('useSpacePreference(key) reads the key of the active Space', () => {
    renderHook(() => useSpacePreference('density'), { wrapper: inSpace('alpha') });
    expect(stored.useSpacePreference).toHaveBeenLastCalledWith('alpha', 'density');
    renderHook(() => useSpacePreference('density'), { wrapper: inSpace('beta') });
    expect(stored.useSpacePreference).toHaveBeenLastCalledWith('beta', 'density');
  });

  it('useSpacePreferences(prefix) lists the active Space only, and defaults to every key', () => {
    renderHook(() => useSpacePreferences('view.'), { wrapper: inSpace('alpha') });
    expect(stored.useSpacePreferences).toHaveBeenLastCalledWith('alpha', 'view.');
    renderHook(() => useSpacePreferences(), { wrapper: inSpace('alpha') });
    expect(stored.useSpacePreferences).toHaveBeenLastCalledWith('alpha', '');
  });

  it('the hook has no way to name another Space: extra arguments are ignored', () => {
    // The type refuses a second argument; a JavaScript caller can still pass one.
    const call = useSpacePreference as unknown as (key: string, other: string) => unknown;
    renderHook(() => call('density', 'beta'), { wrapper: inSpace('alpha') });
    expect(stored.useSpacePreference).toHaveBeenLastCalledWith('alpha', 'density');
  });

  it('throws outside a Space, like useSpace()', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => renderHook(() => useSpacePreference('density'))).toThrow(
      /only available inside a Space/
    );
    quiet.mockRestore();
  });

  it('useSpace() carries the missing scopes the branch hook has', () => {
    const { result } = renderHook(() => useSpace(), { wrapper: inSpace('alpha') });
    expect(result.current.missingScopes).toEqual(['assets:read']);
  });
});

describe('useSpaceTitle names the active Space only, in memory', () => {
  it('sets the title of the active Space and clears it on unmount', () => {
    const { unmount } = renderHook(() => useSpaceTitle('Harbor results'), {
      wrapper: inSpace('alpha'),
    });
    expect(spaceTitleOf('alpha')).toBe('Harbor results');
    expect(spaceTitleOf('beta')).toBeUndefined();
    unmount();
    expect(spaceTitleOf('alpha')).toBeUndefined();
  });

  it('follows a change of title, and an empty title clears it', () => {
    const { rerender } = renderHook(({ title }) => useSpaceTitle(title), {
      wrapper: inSpace('alpha'),
      initialProps: { title: 'one' as string | undefined },
    });
    expect(spaceTitleOf('alpha')).toBe('one');
    rerender({ title: 'two' });
    expect(spaceTitleOf('alpha')).toBe('two');
    rerender({ title: '' });
    expect(spaceTitleOf('alpha')).toBeUndefined();
    rerender({ title: undefined });
    expect(spaceTitleOf('alpha')).toBeUndefined();
  });

  it('throws outside a Space, like useSpace()', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => renderHook(() => useSpaceTitle('x'))).toThrow(/only available inside a Space/);
    quiet.mockRestore();
  });
});
