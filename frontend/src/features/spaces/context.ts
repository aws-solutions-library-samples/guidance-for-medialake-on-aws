import { createContext, useContext } from 'react';
import type { SpaceManifest } from './types';

/** What a mounted Space knows about itself. */
export interface SpaceContextValue {
  id: string;
  manifest: SpaceManifest;
  /** The rest of the path below `/s/<id>/`, without a leading slash ('' at the root). */
  subpath: string;
  /** The Space's declared scopes the user's claims do not grant, in manifest order. */
  missingScopes: string[];
  /** Navigate inside this Space; `subpath` is relative to `/s/<id>/`. */
  navigate: (subpath: string) => void;
}

export const SpaceContext = createContext<SpaceContextValue | null>(null);

/** The active Space. Throws outside a Space, where there is none to describe. */
export function useSpace(): SpaceContextValue {
  const value = useContext(SpaceContext);
  if (!value) throw new Error('useSpace() is only available inside a Space');
  return value;
}
