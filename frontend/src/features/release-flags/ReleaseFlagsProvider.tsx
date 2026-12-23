import { useEffect, useState, type ReactNode } from 'react';
import { OpenFeatureProvider } from '@openfeature/react-sdk';
import { OpenFeature } from '@openfeature/web-sdk';
import { logger } from '@/utils/logger';
import { hasReleaseFlags } from './catalog';
import { createReleaseFlagsProvider } from './createProvider';
import { ReleaseFlagsGate } from './ReleaseFlagsGate';

/**
 * Mount once around the signed-in app shell (the `_layout` route), never above the
 * sign-in screen: the flag request needs an access token.
 *
 * With no flag in the catalog there is nothing to ask the server for, so no provider is
 * registered and no request is made: the app shows at once. The provider polls once a
 * minute from every open tab, and each poll runs the authorizer and the Config service.
 * OpenFeature's own no-op provider answers a read with the default it is given.
 *
 * With flags, on mount it registers the OFREP provider and shows the app through the gate.
 * On unmount (sign-out) it stops the provider's polling so a signed-out tab makes no
 * further requests. The saved copy in localStorage is kept: it holds the same values
 * for everyone, its key has no token in it, and the next sign-in then starts ready.
 */
export function ReleaseFlagsProvider({ children }: { children: ReactNode }) {
  if (!hasReleaseFlags()) return <OpenFeatureProvider>{children}</OpenFeatureProvider>;
  return <PolledReleaseFlags>{children}</PolledReleaseFlags>;
}

function PolledReleaseFlags({ children }: { children: ReactNode }) {
  // Registering the provider is what moves the client to NOT_READY. Until it has been
  // registered the default no-op provider reads as ready, which would open the gate early.
  const [registered, setRegistered] = useState(false);

  useEffect(() => {
    const provider = createReleaseFlagsProvider();
    void Promise.resolve(OpenFeature.setProvider(provider)).catch((error: unknown) => {
      logger.warn('[ReleaseFlags] Provider failed to start; flags read as their defaults', {
        error: error instanceof Error ? error.message : String(error),
      });
    });
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the provider is an external resource this effect registers and closes
    setRegistered(true);

    return () => {
      setRegistered(false);
      void Promise.resolve(provider.onClose?.()).catch(() => undefined);
    };
  }, []);

  if (!registered) return null;

  return (
    <OpenFeatureProvider>
      <ReleaseFlagsGate>{children}</ReleaseFlagsGate>
    </OpenFeatureProvider>
  );
}
