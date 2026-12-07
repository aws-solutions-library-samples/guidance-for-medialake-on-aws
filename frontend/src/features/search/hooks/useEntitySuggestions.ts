/**
 * Suggestions for the `#` picker (entity lens, plan E.3).
 *
 * Two shapes, decided by what the user has typed after the sigil:
 *
 * - **bare `#`** — the tenant's entity TYPES the profile offers as scopes, so the user can
 *   pick what kind of thing to look for. Type-first, exactly as `@` is field-first.
 * - **a fragment** (`#jam`) — entities whose name or alias matches, across every type,
 *   labelled with their type. Picking one writes the canonical `#type:id` token, because
 *   the id is what the server filters on; the NAME is what the row shows, because nobody
 *   recognises a UUID.
 * - **a type then a fragment** (`#person:jam`) — the same lookup, scoped to that type.
 *
 * Why this exists at all: without it the `#` sigil had no suggestion source. Typing `#`
 * showed nothing but search history, and the only way to reach an entity was to already
 * know its UUID — which is "does not work" from the user's seat, however correct the grammar.
 *
 * Name lookup goes through `/search` restricted to entity documents — the same query the
 * entity rail runs — rather than the field-value suggester, because that suggester is a
 * terms aggregation and on `entity.id` would return the UUIDs this picker exists to hide.
 */
import { typeaheadName } from '../nameNormalization';
import { useQuery } from '@tanstack/react-query';

import { api } from '@/shared/api';
import { useEntityTypes } from '@/features/entities/api';

import { RAIL_TYPES } from '../api';
import { hasEntityRail } from '../lens/resolveScope';
import { rememberEntityNames } from '../entityNames';
import { ENTITY_TOKEN_SIGIL, serializeEntityToken, type EntityTokenSigil } from '../entityTokens';
import type { SearchCapabilities, SearchResponse } from '../types';
import type { SuggestionRow } from '../suggestions';

export interface ActiveEntityToken {
  start: number;
  end: number;
  type?: string;
  fragment: string;
}

interface EntityHit {
  entityId?: string;
  name?: string;
  aliases?: string[];
  entityTypeId?: string;
  assetCount?: number;
}

export function useEntitySuggestions({
  active,
  capabilities,
  profileId,
  enabled,
  sigil = ENTITY_TOKEN_SIGIL,
}: {
  active: ActiveEntityToken | null;
  capabilities: SearchCapabilities | undefined;
  profileId?: string;
  enabled: boolean;
  /**
   * Which sigil the rows are written under. `#` rows select on the entity
   * rail; `@` rows become a media selection. Same lookup, different serialization.
   */
  sigil?: EntityTokenSigil;
}): { kind: 'entityType' | 'entity'; rows: SuggestionRow[] }[] {
  const available = hasEntityRail(capabilities);
  const scope = capabilities?.entities?.scopeTypes ?? [];
  const types = useEntityTypes({ enabled: enabled && available });
  const offered = (types.data ?? []).filter((t) => scope.length === 0 || scope.includes(t.id));

  const fragment = active?.fragment.trim() ?? '';
  // The tenant's id for the typed type, whatever its case: `#Person:` looks up people.
  const typedType = active?.type;
  const typeFilter = typedType
    ? (offered.find((t) => t.id.toLowerCase() === typedType.toLowerCase())?.id ?? typedType)
    : undefined;
  const wantsEntities = Boolean(active) && (fragment.length > 0 || Boolean(typeFilter));

  const lookup = useQuery({
    queryKey: ['search', 'entity-suggest', profileId ?? null, typeFilter ?? null, fragment],
    enabled: enabled && available && wantsEntities,
    staleTime: 15_000,
    queryFn: async ({ signal }) => {
      const values: Record<string, string[]> = {};
      if (typeFilter) values['entity.type'] = [typeFilter];
      // The fragment as typed: the entity channel ORs words under its own grammar (search
      // so a two-word fragment still matches on either.
      // Initials mid-typing (`J.D`) are sent as indexed (`JD`), so the lane's prefix reading
      // can find "R.T. Kessler" before the name is finished.
      const q = typeaheadName(fragment);
      const response = await api.post<{ data?: SearchResponse }>(
        'search',
        {
          q,
          semantic: false,
          pageSize: 8,
          // Scope, not a facet: only the entity channel is dispatched.
          types: [...RAIL_TYPES.entities],
          ...(profileId ? { profileId } : {}),
          ...(Object.keys(values).length ? { filters: { values } } : {}),
        },
        { signal }
      );
      const hits = ((response.data?.items ?? []) as EntityHit[]).filter((h) => h.entityId);
      // Seen here first: once a name has been offered, every surface can show it.
      rememberEntityNames(hits.map((h) => ({ id: h.entityId as string, name: h.name ?? '' })));
      return hits;
    },
  });

  if (!active || !available) return [];

  const sections: { kind: 'entityType' | 'entity'; rows: SuggestionRow[] }[] = [];

  // Bare `#`, or a type being typed: offer the types.
  if (!typeFilter) {
    const typeRows: SuggestionRow[] = offered
      .filter(
        (t) =>
          !fragment ||
          t.id.toLowerCase().startsWith(fragment.toLowerCase()) ||
          (t.displayName ?? '').toLowerCase().startsWith(fragment.toLowerCase())
      )
      .slice(0, 8)
      .map((t) => ({
        kind: 'entityType' as const,
        id: `${sigil}entity-type:${t.id}`,
        label: t.displayName || t.id,
        description: serializeEntityToken({ type: t.id }, sigil),
        entityTypeId: t.id,
        sigil,
      }));
    if (typeRows.length > 0) sections.push({ kind: 'entityType', rows: typeRows });
  }

  if (wantsEntities && lookup.data && lookup.data.length > 0) {
    const entityRows: SuggestionRow[] = lookup.data.map((h) => ({
      kind: 'entity' as const,
      id: `${sigil}entity:${h.entityId}`,
      label: h.name ?? h.entityId ?? '',
      description: [h.entityTypeId, h.assetCount ? `${h.assetCount} assets` : null]
        .filter(Boolean)
        .join(' · '),
      entityTypeId: h.entityTypeId,
      entityId: h.entityId,
      sigil,
    }));
    sections.push({ kind: 'entity', rows: entityRows });
  }
  return sections;
}

export { ENTITY_TOKEN_SIGIL };
