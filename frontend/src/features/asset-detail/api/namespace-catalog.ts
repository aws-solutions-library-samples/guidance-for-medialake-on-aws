/**
 * Namespace catalog read — display names + write mode for metadata namespaces.
 *
 * A metadata read returns namespaces by their machine key (`descriptive`, `rights`, …). A
 * namespace IS a block, so the governed record for each one is a block: a
 * `displayName`, and a promotion policy whose `writeMode` decides whether a write lands live
 * (`direct`) or is parked as a candidate awaiting promotion (`review`).
 *
 * ## Why the label and the write mode are two reads
 *
 * They used to be one, because V1's namespace record carried both. V2 splits them because the
 * STORAGE does: a block's promotion policy is a separate config record (`get_block_config` is
 * its own point read), so `GET /schemas/blocks` cannot carry it without the list endpoint doing
 * an extra read per block.
 *
 * The label is needed for every namespace the panel might title, so it stays one list call (the
 * API's 100-item maximum, well above any realistic count). The write mode is read per namespace
 * by the card that renders it — a handful of reads, because a card exists only for a namespace
 * actually present on THIS asset, not for every governed namespace in the tenant.
 *
 * Degrades silently and completely:
 *  - a caller without `schemas:read` gets a 403 and every lookup returns
 *    `undefined` (cards keep rendering their machine key),
 *  - an ad-hoc namespace with no governed record simply has no entry.
 * Nothing here gates the metadata panel; it only decorates it.
 */

import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  api,
  ApiError,
  unwrapListResponse,
  type ApiItemsResponse,
  type ApiResponse,
} from '@/shared/api';

/** How writes to a namespace land: live, policy-gated, or parked for review. */
export type NamespaceWriteMode = 'direct' | 'gated' | 'review';

/** The governed namespace record, trimmed to what the panel renders.
 *
 * `versioningEnabled` is gone rather than moved: it was read from the wire and then never
 * consulted by anything, so carrying it into V2 would have been carrying a field nobody uses.
 */
export interface NamespaceCatalogEntry {
  namespace: string;
  displayName: string;
  /** The block behind the namespace, and its latest published major — what
   *  {@link useNamespaceFieldLabels} reads field display names from. */
  blockId?: string;
  latestMajor?: number;
}

interface BlockWire {
  blockId?: string;
  namespace?: string;
  displayName?: string;
  latestMajor?: number;
}

const NAMESPACE_CATALOG_KEY = ['schemas', 'blocks', 'catalog'] as const;

/** Read the tenant's governed namespaces as a `namespace -> entry` map. */
export function useNamespaceCatalog() {
  const query = useQuery<NamespaceCatalogEntry[]>({
    queryKey: NAMESPACE_CATALOG_KEY,
    queryFn: async () => {
      // `status=active` because a draft block has no published major, so nothing can be
      // written to it — titling a card from one would label something unusable.
      const response = await api.get<ApiItemsResponse<BlockWire>>(
        'schemas/blocks?status=active&pageSize=100'
      );
      return unwrapListResponse(response).map((raw) => ({
        namespace: raw.namespace ?? '',
        displayName: raw.displayName?.trim() || (raw.namespace ?? ''),
        blockId: raw.blockId,
        latestMajor: raw.latestMajor,
      }));
    },
    // Namespace governance changes rarely and this is decoration, not data.
    staleTime: 5 * 60 * 1000,
    // A caller without schemas:read gets a 403 — retrying cannot help.
    retry: false,
  });

  const byNamespace = useMemo(() => {
    const map = new Map<string, NamespaceCatalogEntry>();
    for (const entry of query.data ?? []) {
      if (entry.namespace) map.set(entry.namespace, entry);
    }
    // A pipeline bound to a block through `{{ref:schema.…}}` writes under the block id
    // (`blk-…`), so the asset's metadata is keyed by that id, not by the block's dotted
    // namespace. Index both, without overriding a namespace that is itself a key.
    for (const entry of query.data ?? []) {
      if (entry.blockId && !map.has(entry.blockId)) map.set(entry.blockId, entry);
    }
    return map;
  }, [query.data]);

  return { byNamespace, isPending: query.isPending };
}

/** A governed field's label, as the metadata panel renders it. */
export interface FieldLabel {
  displayName: string;
  unit?: string;
}

interface BlockVersionWire {
  fields?: { fieldId?: string; name?: string }[];
  fieldSnapshot?: { fieldId?: string; displayName?: string; unit?: string | null }[];
}

/**
 * Read the declared display names of a namespace's fields, as `fieldKey -> FieldLabel`.
 *
 * A metadata value is keyed by the field's machine name (`triangleCount`); the block's
 * published major declares its human name (`Triangles`) and unit. The major's `fields`
 * map name to field id and its `fieldSnapshot` carries the record for each id, so one
 * point read covers the whole namespace.
 *
 * Decoration only, and it degrades the same way as {@link useNamespaceCatalog}: no block
 * (an ad-hoc namespace), no `schemas:read`, or a failed read all yield an empty map, and
 * the card keeps rendering machine keys. Keys the block does not declare — a tenant's ad-hoc
 * extras — are simply absent, so they render verbatim.
 */
export function useNamespaceFieldLabels(entry: NamespaceCatalogEntry | undefined) {
  const blockId = entry?.blockId;
  const major = entry?.latestMajor;
  const query = useQuery<Map<string, FieldLabel>>({
    queryKey: ['schemas', 'blocks', blockId, 'versions', major, 'field-labels'] as const,
    enabled: !!blockId && !!major,
    queryFn: async () => {
      const response = await api.get<ApiResponse<BlockVersionWire>>(
        `schemas/blocks/${encodeURIComponent(blockId!)}/versions/${major}`
      );
      const records = new Map(
        (response.data.fieldSnapshot ?? []).map((f) => [f.fieldId ?? '', f] as const)
      );
      const labels = new Map<string, FieldLabel>();
      for (const ref of response.data.fields ?? []) {
        const record = ref.fieldId ? records.get(ref.fieldId) : undefined;
        const displayName = record?.displayName?.trim();
        if (ref.name && displayName) {
          labels.set(ref.name, { displayName, unit: record?.unit ?? undefined });
        }
      }
      return labels;
    },
    // A published major is immutable, so its labels never change under a fixed key.
    staleTime: Infinity,
    retry: false,
  });
  return query.data ?? EMPTY_LABELS;
}

const EMPTY_LABELS: ReadonlyMap<string, FieldLabel> = new Map();

/** One namespace's governance, as the card renders it. */
export interface NamespaceGovernance {
  writeMode: NamespaceWriteMode;
}

interface ConfigWire {
  promotionPolicy?: { writeMode?: string } | null;
}

/**
 * Read one namespace's write mode.
 *
 * `enabled`-gated on a non-empty namespace so a card without one issues nothing. Anything other
 * than an explicit `review` reads as `direct`, and that direction is deliberate: a missing or
 * unreadable policy must not make the chip claim a namespace is gated when it is not — the
 * chip's whole job is to warn that a save may not go live.
 */
export function useNamespaceGovernance(namespace: string) {
  return useQuery<NamespaceGovernance>({
    queryKey: ['schemas', 'blocks', 'by-namespace', namespace, 'config'] as const,
    enabled: !!namespace,
    queryFn: async () => {
      try {
        const response = await api.get<ApiResponse<ConfigWire>>(
          `schemas/blocks/by-namespace/${encodeURIComponent(namespace)}/config`,
          { suppressGlobalError: true }
        );
        const mode = response.data.promotionPolicy?.writeMode;
        return {
          writeMode: mode === 'review' || mode === 'gated' ? mode : 'direct',
        };
      } catch (error) {
        // An optional namespace may have values before it has schema decoration.
        // A missing config is therefore a normal raw-schema fallback, not a page error.
        if (ApiError.isApiError(error) && error.status === 404) return { writeMode: 'direct' };
        throw error;
      }
    },
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

// Lane level declarations

/**
 * These types describe the operator-authored `levels` block on a segment-grain
 * namespace record. They live here because that record is a Schema Service
 * concept, but the CLIENT no longer reads those records: the block arrives
 * already attached to each marker bar (`MarkerBar.levels`), passed through
 * untouched by the projection.
 *
 * The client-side read that used to fetch them (`useSegmentNamespaceCatalog`) is
 * deleted. It was a second, independent source for a lane's label, group,
 * ordering and colour — the one the Segment Metadata tab used while the player
 * used the projection, which is exactly how the two surfaces could disagree about
 * the same lane.
 */

/** One value of a lane's declared level hierarchy. */
export interface LaneLevelValue {
  value: string;
  label?: string | null;
  color?: string | null;
  order?: number | null;
}

/**
 * A lane's tree-presentation block: `field` names an enum field on the bound
 * schema, matched against each row's payload; `display` declares whether levels
 * render nested under one lane or split into sibling lanes.
 */
export interface LaneLevels {
  field: string;
  display?: 'nested' | 'split';
  values?: LaneLevelValue[];
}
