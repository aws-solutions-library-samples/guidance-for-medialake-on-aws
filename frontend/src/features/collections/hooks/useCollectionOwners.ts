/**
 * Owner-name resolution for collection lists.
 *
 * The list route returns `ownerId` — a raw uuid — and no owner name. So the card's
 * Owner field could never render anything: the toggle existed, the preference
 * persisted, and no card ever changed. A control that does nothing is worse than an
 * absent one, because it costs the user a click to discover it is broken.
 *
 * Names come from the same tenant directory the share picker uses
 * (`GET /collections/shareable-principals`), which is already cached and eagerly
 * loaded when a collection is opened — so this usually costs no request at all.
 *
 * Degrades to NOTHING, never to a uuid. A caller without `collections.members:add`
 * gets a 403 from the directory, and showing `e4c824a8-c071-7089…` in an Owner column
 * would be the same unusable-opaque-id problem the picker was built to fix. An absent
 * name reads as "unknown"; a uuid reads as broken.
 */

import { useMemo } from 'react';

import { useShareablePrincipals } from '../api';
import type { Collection } from '../types';

/** A collection whose owner has been resolved to a display name where possible. */
export interface CollectionWithOwner extends Collection {
  owner?: { id: string; name: string };
}

export function useCollectionOwners(collections: Collection[] | undefined) {
  // Shared cache entry with the share picker; no extra request when already warm.
  const { data } = useShareablePrincipals();

  const namesById = useMemo(() => {
    const map = new Map<string, string>();
    for (const user of data?.users ?? []) map.set(user.id, user.name);
    for (const team of data?.teams ?? []) map.set(team.id, team.name);
    return map;
  }, [data]);

  return useMemo<CollectionWithOwner[]>(
    () =>
      (collections ?? []).map((collection) => {
        // An owner may be a user OR a team, and either may be absent.
        const ownerId = collection.ownerId ?? collection.ownerTeamId;
        if (!ownerId) return collection;
        const name = namesById.get(ownerId);
        // No name resolved → leave `owner` unset so the card omits the field rather
        // than printing an id.
        return name ? { ...collection, owner: { id: ownerId, name } } : collection;
      }),
    [collections, namesById]
  );
}
