import type { ReactNode } from 'react';
import { DefaultNotFoundComponent } from '@/shared/components/errors/DefaultNotFoundComponent';
import { useLatchedReleaseFlag } from './LatchedReleaseFlags';

/**
 * Draws its children only while the `spaces` release flag is on; with it off the address is
 * main's "Page not found". Give it children that load their Spaces code on demand
 * (`lazySpacesModule`): with the flag off they are never drawn, so that code is never requested.
 *
 * It decides what is drawn. It is not access control: the server's permission checks decide
 * who may do what.
 */
export function SpacesOnly({ children }: { children: ReactNode }) {
  const on = useLatchedReleaseFlag('spaces');
  return on ? <>{children}</> : <DefaultNotFoundComponent />;
}
