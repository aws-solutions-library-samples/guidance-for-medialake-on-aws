/** Sets the default control size for a region; see `controlSizeContext.ts`. */
import type { ReactNode } from 'react';
import { ControlSizeContext, type ControlSize } from './controlSizeContext';

export function ControlSizeProvider({
  size,
  children,
}: {
  size: ControlSize;
  children: ReactNode;
}) {
  return <ControlSizeContext.Provider value={size}>{children}</ControlSizeContext.Provider>;
}
