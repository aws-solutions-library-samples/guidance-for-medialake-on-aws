/**
 * Names for the entities a query SELECTS, when nothing on the page has taught them yet.
 *
 * The name cache (`entityNames`) is fed by the entity rail and the `#` picker, so a reader who
 * typed the token learns the name along the way. A DEEP LINK under `scope=assets` has neither:
 * the chip would read `Entity: entity-2c39…`, which is an id, not a label. This resolves the
 * unknown ids once through `GET /entities/{id}` — the same cache key the detail route uses —
 * and remembers them. Ids that fail (deleted, foreign) stay unresolved and the chip keeps the
 * id, which is honest.
 */

import { useEffect } from 'react';
import { useQueries } from '@tanstack/react-query';
import { entityKeys, fetchEntity } from '@/features/entities/api';
import { rememberEntityNames, useEntityNames } from '../entityNames';

export function useSelectedEntityNames(entityIds: readonly string[]): void {
  const known = useEntityNames();
  const unknown = entityIds.filter((id) => !known[id]);
  const results = useQueries({
    queries: unknown.map((id) => ({
      queryKey: entityKeys.detail(id),
      queryFn: () => fetchEntity(id),
      staleTime: 60 * 1000,
      retry: false,
    })),
  });
  const learned = results
    .map((r, i) => (r.data?.name ? { id: unknown[i], name: r.data.name } : null))
    .filter((x): x is { id: string; name: string } => x !== null);
  const signature = learned.map((x) => `${x.id}=${x.name}`).join('|');
  useEffect(() => {
    if (learned.length) rememberEntityNames(learned);
    // `signature` is the content of `learned`; the array identity changes every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);
}
