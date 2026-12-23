import { useEffect, useState, type ReactNode } from 'react';
import { useOpenFeatureClientStatus } from '@openfeature/react-sdk';
import { ProviderStatus } from '@openfeature/web-sdk';

/** The longest the app waits for the first flag list. */
export const RELEASE_FLAGS_GATE_TIMEOUT_MS = 3000;

/**
 * Hold the app back until the flags are known, but never for long.
 *
 * It shows its children as soon as the provider is ready, has failed, or 3 seconds have
 * passed, whichever is first. After that the app stays on screen whatever the provider
 * does. A failed or slow load shows every flag at its catalog default, so it can never
 * block sign-in. With a saved copy in localStorage the provider is ready at once.
 */
export function ReleaseFlagsGate({ children }: { children: ReactNode }) {
  const status = useOpenFeatureClientStatus();
  const settled = status !== ProviderStatus.NOT_READY;
  const [open, setOpen] = useState(false);

  // Once settled the gate stays open, whatever the provider does next.
  if (settled && !open) setOpen(true);

  useEffect(() => {
    if (open) return;
    const timer = setTimeout(() => setOpen(true), RELEASE_FLAGS_GATE_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [open]);

  return open || settled ? <>{children}</> : null;
}
