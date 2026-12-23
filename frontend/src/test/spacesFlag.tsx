/**
 * Set the `spaces` release flag in a test, through the real OpenFeature client and the real
 * latch (`LatchedReleaseFlags`), so a test that renders `AppLayout` or a Space route sees what a
 * page load sees.
 *
 *   beforeEach(() => setSpacesFlag(true));
 *   afterEach(clearSpacesFlag);
 *   render(<WithSpacesFlag><AppLayout /></WithSpacesFlag>);
 *
 * Set the flag before the first render: the latch reads it once, when `WithSpacesFlag` mounts.
 */
import type { ReactNode } from 'react';
import { OpenFeatureProvider } from '@openfeature/react-sdk';
import { InMemoryProvider, OpenFeature } from '@openfeature/web-sdk';
import { LatchedReleaseFlags } from '@/features/release-flags/LatchedReleaseFlags';

export async function setSpacesFlag(on: boolean): Promise<void> {
  await OpenFeature.setProviderAndWait(
    new InMemoryProvider({
      spaces: {
        disabled: false,
        variants: { on: true, off: false },
        defaultVariant: on ? 'on' : 'off',
      },
    })
  );
}

export async function clearSpacesFlag(): Promise<void> {
  await OpenFeature.clearProviders();
}

export function WithSpacesFlag({ children }: { children: ReactNode }) {
  return (
    <OpenFeatureProvider>
      <LatchedReleaseFlags>{children}</LatchedReleaseFlags>
    </OpenFeatureProvider>
  );
}
