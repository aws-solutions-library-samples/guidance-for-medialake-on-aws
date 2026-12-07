/**
 * Who the Regions page acts for: the signed-in tenant, or `PLATFORM`.
 *
 * A tenant's regions serve its pipelines and storage. AI Models locations attach only to
 * `PLATFORM` satellites (self-hosted models are deployment-wide), and `PLATFORM` is no tenant a
 * user can select, so the page asks for it with `?owner=platform`; the API allows that only with
 * `platform.locations:manage`. Every region call on the page carries the same owner.
 */

import { createContext, useContext } from 'react';

export type RegionOwner = 'tenant' | 'platform';

export const RegionOwnerContext = createContext<RegionOwner>('tenant');

export function useRegionOwner(): RegionOwner {
  return useContext(RegionOwnerContext);
}

/** `path` with `owner=platform` added when the page acts for `PLATFORM`. */
export function withOwner(path: string, owner: RegionOwner): string {
  if (owner !== 'platform') return path;
  return `${path}${path.includes('?') ? '&' : '?'}owner=platform`;
}
