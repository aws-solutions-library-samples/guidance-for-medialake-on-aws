/**
 * The namespace vocabulary a metadata binding picker offers.
 *
 * ## Why a new reader rather than the existing one
 *
 * `useMetadataNamespace(ns)` resolves ONE namespace by id — it is a labeller, not a lister.
 * The only lister in the repo lives in `features/asset-detail/api/namespace-catalog.ts`,
 * and reaching into another feature for it would be the cross-feature import that got the
 * capabilities reader promoted to `@/shared/api` in the first place. This is the same
 * endpoint with the filter this feature needs.
 *
 * ## `scope=entity`, and what that does NOT promise
 *
 * The endpoint filters by `scope` and `grain`, never by entity type — there is no
 * "namespaces applicable to type X" read anywhere. So the picker offers every
 * entity-scoped namespace and says exactly that. Narrowing to the bound type would be a
 * claim the platform cannot make, and a picker that silently hid a legitimate namespace is
 * worse than one that offers a few too many.
 *
 * `retry: false` matches the sibling readers: a caller without `schemas:read` gets a 403,
 * and retrying cannot turn that into a list.
 */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiListResponse } from '@/shared/api';

/** One entity-scoped namespace a metadata section may bind. */
export interface NamespaceOption {
  namespace: string;
  displayName?: string;
}

interface RawNamespace {
  namespace?: string;
  displayName?: string;
}

/** The API's page maximum — well above any realistic governed-namespace count. */
const PAGE_SIZE = 100;

export const namespaceCatalogKey = ['schemas', 'blocks', { scope: 'entity' }] as const;

/**
 * List the namespaces a metadata section may bind.
 *
 * Filtered to `scope=entity`, which is a real V2 filter rather than a V1 leftover: a block
 * declares which family it serves and `GET /schemas/blocks` narrows on it. `status=active`
 * is the second filter that matters — a draft block has no published major to render.
 *
 * `enabled: false` subscribes without fetching, for an inspector whose current selection
 * has no namespace binding to configure — the page-open read set stays what the tests
 * pin it to.
 */
export function useEntityNamespaces(options?: { enabled?: boolean }) {
  return useQuery<NamespaceOption[]>({
    queryKey: namespaceCatalogKey,
    enabled: options?.enabled ?? true,
    queryFn: async () => {
      const response = await api.get<ApiListResponse<RawNamespace>>(
        `schemas/blocks?scope=entity&status=active&pageSize=${PAGE_SIZE}`
      );
      return response.data.items
        .map((raw) => ({
          namespace: raw.namespace ?? '',
          ...(raw.displayName ? { displayName: raw.displayName } : {}),
        }))
        .filter((entry) => entry.namespace !== '')
        .sort((a, b) => a.namespace.localeCompare(b.namespace));
    },
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
}
