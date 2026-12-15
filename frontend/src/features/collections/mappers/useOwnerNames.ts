/**
 * Owner-name resolution for collection lists.
 *
 * The API returns an owner as `{ kind, id }` and no name. Names come from the same tenant
 * directory the share picker uses (`GET collections/shareable-principals`), which is
 * already cached when a collection is open, so this usually costs no request.
 *
 * It degrades to nothing, never to an id: a caller without sharing rights gets a 403 from
 * the directory, and an opaque id in an Owner column reads as broken where an absent name
 * reads as unknown.
 */

import { useShareablePrincipals } from '../api';
import type { CollectionOwner } from '../types';

export function useOwnerNames(): (owner: CollectionOwner) => string | undefined {
  const { data } = useShareablePrincipals();
  const users = new Map((data?.users ?? []).map((u) => [u.id, u.name]));
  const teams = new Map((data?.teams ?? []).map((tm) => [tm.id, tm.name]));
  return (owner) => {
    if (owner.kind === 'user') return users.get(owner.id);
    if (owner.kind === 'team') return teams.get(owner.id);
    return undefined;
  };
}
