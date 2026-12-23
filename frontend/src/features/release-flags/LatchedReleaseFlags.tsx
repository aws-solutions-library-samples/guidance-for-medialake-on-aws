import { createContext, useContext, useState, type ReactNode } from 'react';
import { useReleaseFlag } from './useReleaseFlag';

/**
 * Release flags read once per page load.
 *
 * A flag that swaps whole screens must not swap while a person works: a poll (every minute
 * and on tab focus) can change what `useReleaseFlag` returns, and a layout that followed it
 * would remount a running chat or an upload. This provider reads the flag on its first
 * render and keeps that value until it unmounts (a page load, or a sign-out).
 *
 * Mount it inside `ReleaseFlagsProvider`: the gate there holds the app back (up to 3
 * seconds) until the first flag list is known, so the first render here already sees the
 * saved copy or the server's answer. A slower answer is not applied; it is saved and the next
 * page load uses it.
 */
interface Latched {
  readonly spaces: boolean;
}

const LatchedContext = createContext<Latched | null>(null);

export function LatchedReleaseFlags({ children }: { children: ReactNode }) {
  const live = useReleaseFlag('spaces');
  const [latched] = useState<Latched>(() => ({ spaces: live }));
  return <LatchedContext.Provider value={latched}>{children}</LatchedContext.Provider>;
}

/** The value of a flag as it was when this page load began. Throws outside the provider. */
export function useLatchedReleaseFlag(key: 'spaces'): boolean {
  const latched = useContext(LatchedContext);
  if (!latched) {
    // A missing provider must not read as "off": that would hide Spaces with no sign why.
    throw new Error('useLatchedReleaseFlag must be used inside <LatchedReleaseFlags>');
  }
  return latched[key];
}
