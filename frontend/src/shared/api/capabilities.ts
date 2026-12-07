/**
 * Effective-capabilities data plane.
 *
 * **A PLATFORM contract, not a feature's.** This module lived in
 * `features/asset-detail/api/` until the entity-page metadata sections made it load-bearing for a
 * second feature (the entity-page metadata sections read their edit affordances
 * from it: "the renderer computes no permissions"). A feature module
 * reaching into another feature's `api/` for its permission truth is the wrong
 * dependency direction, so it moved here. Import it as
 * `@/shared/api/capabilities`; it is deliberately NOT in the `@/shared/api`
 * barrel, so a consumer states the dependency explicitly.
 *
 * `GET /v1/schemas/capabilities?effective=true` — the tenant-scoped capability
 * document with each key's `editable` flag intersected against the CALLER's
 * `metadata_grants` at read time (deny-by-default when grants are unknown). The
 * asset metadata panel reads this to decide edit affordances:
 *
 * - a field the effective document marks `editable=true` → inline click-to-edit;
 * - `editable=false` → read-only, no affordance;
 * - a whole namespace where the caller holds no write grant → the card renders
 *   read-only with an explanatory tooltip.
 *
 * **Per-namespace grants (`metadataNamespaces`, effective-only):** the effective
 * document carries a `metadataNamespaces` section — a map of
 * `{ "<namespace-or-*>": { write, promote, rollback } }` rendering the caller's
 * OWN grants (one entry per namespace pattern, plus a `"*"` entry for a wildcard
 * grant). This SUPERSEDES the launch scope-wildcard interpretation: a field's
 * editability is now resolved PER NAMESPACE via {@link
 * EffectiveCapabilities.canWriteNamespace} (exact key match, then the `"*"`
 * wildcard, else deny-by-default), so a caller with a write grant on one
 * namespace no longer sees edit affordances on every namespace. For a field that
 * IS enumerated in a scope's resolvable-type `keys`, editability is the key's
 * effective `editable` AND `canWriteNamespace(namespace)`; an un-enumerated
 * namespace field resolves to `canWriteNamespace(namespace)` alone. Promote and
 * rollback affordances gate on `canPromoteNamespace` / `canRollbackNamespace`.
 *
 * **Caching:** the effective variant is `Cache-Control: private`
 * with an ETag that varies per grant set; the browser honours `If-None-Match`
 * transparently (304 → served from cache). React Query's `staleTime` is aligned
 * to the 60s server cache so the client re-validates at most once a minute.
 */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';

/** Per-key capability tuple (structural only — no values). */
export interface CapabilityKey {
  editable?: boolean;
  searchable?: boolean;
  filterable?: boolean;
  sortable?: boolean;
  match?: string[];
  type?: string;
}

/** One resolvable-type block from the capabilities document. */
export interface ResolvableTypeEntry {
  kind?: string;
  displayName?: string;
  displayField?: string;
  keys?: Record<string, CapabilityKey>;
  deprecated?: boolean;
  dormant?: boolean;
}

/**
 * One namespace's grant tuple from the effective document's `metadataNamespaces`
 * section — the caller's own union of grant actions for that namespace pattern.
 */
export interface NamespaceGrant {
  write?: boolean;
  promote?: boolean;
  rollback?: boolean;
}

/** The capabilities document body (`data` in the response envelope). */
export interface CapabilitiesDocument {
  resolvableTypes?: Record<string, ResolvableTypeEntry>;
  /**
   * Effective-only: the caller's per-namespace grants keyed by namespace pattern
   * (a literal namespace name or `"*"` for a wildcard grant). Absent on the
   * intrinsic document.
   */
  metadataNamespaces?: Record<string, NamespaceGrant>;
  [key: string]: unknown;
}

const CAPABILITIES_STALE_MS = 60 * 1000; // matches server Cache-Control max-age

/**
 * The capabilities query key.
 *
 * Exported because a 403 on a metadata write means the caller's grants
 * changed between render and submit, and the edit affordance has to re-resolve —
 * which is an invalidation of THIS key, not a toast. A consumer that derived the
 * tuple by hand would silently stop invalidating the day the key changed.
 */
export const capabilitiesKey = (effective: boolean) =>
  ['schemas', 'capabilities', { effective }] as const;

/**
 * Options shared by the document read and the resolver over it.
 *
 * `enabled` exists for a caller that needs the document only in a state it can
 * decide BEFORE reading it — the entity page's key-art chip, which is gated on an
 * author toggle and a server-evaluated action first, and must not turn a
 * conditional affordance into an unconditional page-open request (the fan-out test pins the
 * page-open read set exactly). Defaults to `true`, so every existing call site is
 * unchanged; observers share one query entry, so an enabled one still fetches for
 * a disabled one.
 */
export interface CapabilitiesQueryOptions {
  enabled?: boolean;
}

/**
 * Fetch the effective capabilities document for the caller's tenant.
 *
 * The browser HTTP cache serves the 304 revalidation transparently via the
 * private ETag; React Query keeps it fresh for {@link CAPABILITIES_STALE_MS}.
 */
export function useEffectiveCapabilities(options?: CapabilitiesQueryOptions) {
  return useQuery({
    queryKey: capabilitiesKey(true),
    enabled: options?.enabled ?? true,
    queryFn: async () => {
      const response = await api.get<ApiResponse<CapabilitiesDocument>>(
        'schemas/capabilities?effective=true'
      );
      return response.data;
    },
    staleTime: CAPABILITIES_STALE_MS,
    // Grants are structural to the ETag; a background refetch on focus would
    // only re-issue the (cheap, cache-validated) request, so keep it lazy.
    refetchOnWindowFocus: false,
  });
}

/**
 * Capability-aware editability resolver derived from the effective document.
 *
 * The resolver is namespace-grained (superseding the launch scope-wildcard
 * fallback). `canWriteNamespace` / `canPromoteNamespace` / `canRollbackNamespace`
 * read the effective `metadataNamespaces` section: exact namespace key match
 * first, else the `"*"` wildcard entry, else `false` (deny-by-default; also
 * `false` while loading or on a document miss).
 *
 * `isFieldEditable(typeToken, namespace, field)` — a field enumerated in that
 * resolvable type's `keys` keeps its effective `editable` (capability truth)
 * intersected with `canWriteNamespace(namespace)`; an un-enumerated namespace
 * field resolves to `canWriteNamespace(namespace)` alone.
 *
 * `typeToken` is a **resolvable-type key of the document** — `'asset'` for the
 * asset family, an entity TYPE NAME (`'person'`, `'episode'`) for an entity. It
 * used to be a `CapabilityScope` union of one member behind an identity map
 * (`{asset: 'asset'}`), which narrowed the parameter to less than the document
 * already supports: `resolvableTypes` enumerates every ACTIVE entity type keyed
 * by type name. The narrowing made `isFieldEditable` unreachable for entities for
 * no benefit, so it is gone. An unknown token is a `keys` MISS, which is exactly
 * the un-enumerated branch — deny-by-default is unchanged.
 */
export interface EffectiveCapabilities {
  /** Whether the caller holds a `write` grant on this namespace (effective). */
  canWriteNamespace: (namespace: string) => boolean;
  /** Whether the caller holds a `promote` grant on this namespace (effective). */
  canPromoteNamespace: (namespace: string) => boolean;
  /** Whether the caller holds a `rollback` grant on this namespace (effective). */
  canRollbackNamespace: (namespace: string) => boolean;
  /** Whether a specific namespace field is editable (effective, per-namespace). */
  isFieldEditable: (typeToken: string, namespace: string, field: string) => boolean;
  /** True while the document has not yet resolved (defer affordances). */
  isLoading: boolean;
  /** The raw document, for advanced consumers. */
  document: CapabilitiesDocument | undefined;
}

/**
 * Hook returning a namespace-aware editability resolver over the effective
 * document.
 *
 * Consumers gate field edit affordances on `isFieldEditable`; the whole-card
 * read-only + tooltip state keys off `!canWriteNamespace(namespace)`, and
 * promote/rollback affordances off `canPromoteNamespace` / `canRollbackNamespace`.
 */
export function useEffectiveEditability(options?: CapabilitiesQueryOptions): EffectiveCapabilities {
  const { data: document, isLoading } = useEffectiveCapabilities(options);

  const typeEntry = (typeToken: string): ResolvableTypeEntry | undefined =>
    document?.resolvableTypes?.[typeToken];

  // Exact namespace key first, then the "*" wildcard entry; else undefined.
  const grantFor = (namespace: string): NamespaceGrant | undefined => {
    const namespaces = document?.metadataNamespaces;
    if (!namespaces) return undefined;
    return namespaces[namespace] ?? namespaces['*'];
  };

  const canWriteNamespace = (namespace: string): boolean => grantFor(namespace)?.write === true;
  const canPromoteNamespace = (namespace: string): boolean => grantFor(namespace)?.promote === true;
  const canRollbackNamespace = (namespace: string): boolean =>
    grantFor(namespace)?.rollback === true;

  const isFieldEditable = (typeToken: string, namespace: string, field: string): boolean => {
    const canWrite = canWriteNamespace(namespace);
    const key = typeEntry(typeToken)?.keys?.[field];
    // An enumerated key contributes its capability truth, intersected with the
    // per-namespace write grant; an un-enumerated field relies on the grant.
    if (key) return key.editable === true && canWrite;
    return canWrite;
  };

  return {
    canWriteNamespace,
    canPromoteNamespace,
    canRollbackNamespace,
    isFieldEditable,
    isLoading,
    document,
  };
}
