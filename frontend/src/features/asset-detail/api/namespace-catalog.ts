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
 * The label is needed for every namespace the panel might title, so it is one list read that
 * follows the cursor to the last page (100 blocks a page). The write mode is read per namespace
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
import { useQueries, useQuery } from '@tanstack/react-query';
import {
  displayOrder,
  jobsFrom,
  readFieldDisplay,
  readUnnamedKeys,
  showOfFrom,
  type FieldDisplayEntry,
  type FieldShow,
  type UnnamedKeys,
} from '../components/panels/asset-metadata/metadata-model';
import { useI18n } from '@/i18n';
import { pickLocalized, readValueNames } from '@/shared/utils/localizedName';
import { FIELD_UNITS, type FieldJob, type FieldUnit } from '@/features/schema/jobs';
import type { FieldFormat } from '@/shared/utils/fieldValue';
import { api, ApiError, unwrapListResponse, type ApiResponse } from '@/shared/api';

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
  /**
   * The block's one display list (`presentation.fieldDisplay`): list order is draw order, and
   * each entry's `show` is `card`, `more` or `hidden`. Empty when none is set.
   */
  fieldDisplay?: readonly FieldDisplayEntry[];
  /** What the block does with a key it does not name; `more` when unset. */
  unnamedKeys?: UnnamedKeys;
}

interface BlockWire {
  blockId?: string;
  namespace?: string;
  displayName?: string;
  latestMajor?: number;
  // Either spelling is read: block reads answer in the record's snake_case, requests and the
  // entity type read are camelCase.
  presentation?: {
    fieldDisplay?: unknown;
    field_display?: unknown;
    unnamedKeys?: unknown;
    unnamed_keys?: unknown;
  } | null;
}

interface BlockPageWire {
  items: BlockWire[];
  pagination?: { hasMore?: boolean; nextCursor?: string | null };
}

const BLOCK_PAGE_SIZE = 100;
/** A runaway guard: 100 pages of 100 is far past any real tenant. */
const MAX_BLOCK_PAGES = 100;

/** Every active block of the tenant, following the cursor to the last page. */
async function readAllActiveBlocks(): Promise<BlockWire[]> {
  const blocks: BlockWire[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_BLOCK_PAGES; page += 1) {
    const cursorParam = cursor ? `&cursor=${encodeURIComponent(cursor)}` : '';
    // `status=active` because a draft block has no published major, so nothing can be
    // written to it — titling a card from one would label something unusable.
    const response = await api.get<{ data: BlockPageWire }>(
      `schemas/blocks?status=active&pageSize=${BLOCK_PAGE_SIZE}${cursorParam}`
    );
    blocks.push(...unwrapListResponse(response));
    const pagination = response.data.pagination;
    if (!pagination?.hasMore || !pagination.nextCursor) break;
    cursor = pagination.nextCursor;
  }
  return blocks;
}

const NAMESPACE_CATALOG_KEY = ['schemas', 'blocks', 'catalog'] as const;

/** Read the tenant's governed namespaces as a `namespace -> entry` map. */
export function useNamespaceCatalog() {
  const query = useQuery<NamespaceCatalogEntry[]>({
    queryKey: NAMESPACE_CATALOG_KEY,
    queryFn: async () => {
      const blocks = await readAllActiveBlocks();
      return blocks.map((raw) => ({
        namespace: raw.namespace ?? '',
        displayName: raw.displayName?.trim() || (raw.namespace ?? ''),
        blockId: raw.blockId,
        latestMajor: raw.latestMajor,
        fieldDisplay: readFieldDisplay(
          raw.presentation?.fieldDisplay ?? raw.presentation?.field_display
        ),
        unnamedKeys: readUnnamedKeys(
          raw.presentation?.unnamedKeys ?? raw.presentation?.unnamed_keys
        ),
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
    // Metadata is keyed by the namespace a block claims, never by the block id: a write
    // under a name no block claims is refused.
    return map;
  }, [query.data]);

  return { byNamespace, isPending: query.isPending };
}

/** A governed field's label, as the metadata panel renders it. */
export interface FieldLabel {
  /** The catalog display name in the user's language; the default name when none is set. */
  displayName: string;
  unit?: string;
}

/** One field of the live version, as the version's `fieldSnapshot` carries it. */
interface FieldRecord {
  type?: string;
  displayName?: string;
  displayNames?: Record<string, string>;
  /** An enum field's value names: stored value to locale to text. */
  valueNames?: Record<string, Record<string, string>>;
  /** A list of objects' item keys a screen joins to draw one item. */
  itemLabel?: string[];
  /** The unit as the catalog wrote it, for the label. */
  unit?: string | null;
}

interface BlockVersionWire {
  fields?: { fieldId?: string; name?: string }[];
  fieldSnapshot?: {
    fieldId?: string;
    type?: string;
    displayName?: string;
    displayNames?: Record<string, string> | null;
    valueNames?: Record<string, Record<string, string>> | null;
    itemLabel?: string[] | null;
    unit?: string | null;
  }[];
}

const UNIT_SET: readonly string[] = FIELD_UNITS;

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
  return useNamespaceFieldNames(entry).labels;
}

/** The declared labels of a namespace's fields, and its field names in the version's order. */
export interface NamespaceFieldNames {
  /** Each field's display name in the user's language, then the default name. */
  labels: ReadonlyMap<string, FieldLabel>;
  /** Wire names of the live version's fields, in the version's own order. Empty until the
   *  version is read, and for a namespace with no block. */
  versionNames: readonly string[];
  /** Each field's catalog type (`string`, `enum`, `number`, …) by wire name, from the
   *  version's `fieldSnapshot`. A name whose snapshot record is missing has no entry. */
  types: ReadonlyMap<string, string>;
  /** Each field's catalog type and unit by wire name: what a value is formatted from. */
  formats: ReadonlyMap<string, FieldFormat>;
}

interface VersionRead {
  versionNames: string[];
  records: Map<string, FieldRecord>;
}

/**
 * One read of the block's live major, shared by {@link useNamespaceFieldLabels} and the
 * card's display order: the labels, formats and the version's field names come from one
 * `fields` list. The read holds the raw records; the user's language is applied after it, so
 * a language switch relabels without a second read.
 */
/** The query that reads a block's live major: its field names and each field's catalog record. */
function versionReadQuery(blockId: string | undefined, major: number | undefined) {
  return {
    queryKey: ['schemas', 'blocks', blockId, 'versions', major, 'field-labels'] as const,
    enabled: !!blockId && !!major,
    queryFn: async (): Promise<VersionRead> => {
      const response = await api.get<ApiResponse<BlockVersionWire>>(
        `schemas/blocks/${encodeURIComponent(blockId!)}/versions/${major}`
      );
      const snapshot = new Map(
        (response.data.fieldSnapshot ?? []).map((f) => [f.fieldId ?? '', f] as const)
      );
      const versionNames: string[] = [];
      const records = new Map<string, FieldRecord>();
      for (const ref of response.data.fields ?? []) {
        if (ref.name) versionNames.push(ref.name);
        const record = ref.fieldId ? snapshot.get(ref.fieldId) : undefined;
        if (!ref.name || !record) continue;
        records.set(ref.name, {
          type: record.type,
          displayName: record.displayName,
          displayNames: record.displayNames ?? undefined,
          valueNames: readValueNames(record.valueNames),
          itemLabel: Array.isArray(record.itemLabel)
            ? record.itemLabel.filter((key): key is string => typeof key === 'string')
            : undefined,
          unit: record.unit ?? null,
        });
      }
      return { versionNames, records };
    },
    // A published major is immutable, so its labels never change under a fixed key.
    staleTime: Infinity,
    retry: false,
  };
}

/** A field's format from its catalog record; a unit outside the closed set is no unit. */
function formatOf(record: FieldRecord): FieldFormat | null {
  if (!record.type) return null;
  const unit = record.unit && UNIT_SET.includes(record.unit) ? record.unit : null;
  const format: FieldFormat = { type: record.type, unit: unit as FieldUnit | null };
  if (record.valueNames && Object.keys(record.valueNames).length > 0) {
    format.valueNames = record.valueNames;
  }
  if (record.itemLabel && record.itemLabel.length > 0) format.itemLabel = record.itemLabel;
  return format;
}

/**
 * The formats of every block whose namespace starts with `prefix` (`technical.` for the
 * technical blocks), merged by field name: where two blocks name a field, the namespace that
 * sorts first answers. A key no block names has no entry, and a screen then shows it by its
 * runtime type. A caller without `schemas:read` gets an empty map, as everywhere else.
 */
export function useNamespaceFormats(prefix: string): ReadonlyMap<string, FieldFormat> {
  const { byNamespace } = useNamespaceCatalog();
  const entries = useMemo(
    () =>
      [...byNamespace.values()]
        .filter((entry) => entry.namespace.startsWith(prefix))
        .sort((a, b) => (a.namespace < b.namespace ? -1 : 1)),
    [byNamespace, prefix]
  );
  const reads = useQueries({
    queries: entries.map((entry) => versionReadQuery(entry.blockId, entry.latestMajor)),
  });
  const stamp = reads.map((read) => read.dataUpdatedAt).join(',');
  return useMemo(() => {
    const merged = new Map<string, FieldFormat>();
    for (const read of reads) {
      for (const [name, record] of read.data?.records ?? []) {
        const format = formatOf(record);
        if (format && !merged.has(name)) merged.set(name, format);
      }
    }
    return merged;
    // The reads array is rebuilt every render; its results' timestamps are what changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stamp]);
}

export function useNamespaceFieldNames(
  entry: NamespaceCatalogEntry | undefined
): NamespaceFieldNames {
  const { currentLanguage } = useI18n('common');
  const blockId = entry?.blockId;
  const major = entry?.latestMajor;
  const query = useQuery<VersionRead>(versionReadQuery(blockId, major));
  const data = query.data;
  return useMemo(
    () => (data ? namesFrom(data, currentLanguage) : EMPTY_NAMES),
    [data, currentLanguage]
  );
}

/** A version read's labels (in `language`), types and formats by field name. */
function namesFrom(data: VersionRead, language: string): NamespaceFieldNames {
  const labels = new Map<string, FieldLabel>();
  const types = new Map<string, string>();
  const formats = new Map<string, FieldFormat>();
  for (const [name, record] of data.records) {
    if (record.type) {
      types.set(name, record.type);
      const format = formatOf(record);
      if (format) formats.set(name, format);
    }
    const displayName = pickLocalized(
      record.displayNames,
      language,
      record.displayName ?? ''
    ).trim();
    if (displayName) labels.set(name, { displayName, unit: record.unit ?? undefined });
  }
  return { labels, versionNames: data.versionNames, types, formats };
}

/**
 * The labels and formats of several namespaces' fields, one read per block (shared with the
 * cards through the same query key), keyed by namespace. A namespace with no block, or whose
 * read is not back yet, has no entry. For a screen that has to see what every card draws.
 */
export function useNamespaceFieldTexts(
  namespaces: readonly string[]
): ReadonlyMap<string, NamespaceFieldNames> {
  const { currentLanguage } = useI18n('common');
  const { byNamespace } = useNamespaceCatalog();
  const entries = useMemo(
    () =>
      namespaces.flatMap((namespace) => {
        const entry = byNamespace.get(namespace);
        return entry?.blockId ? [entry] : [];
      }),
    [namespaces, byNamespace]
  );
  const reads = useQueries({
    queries: entries.map((entry) => versionReadQuery(entry.blockId, entry.latestMajor)),
  });
  const stamp = reads.map((read) => read.dataUpdatedAt).join(',');
  return useMemo(() => {
    const texts = new Map<string, NamespaceFieldNames>();
    entries.forEach((entry, index) => {
      const data = reads[index]?.data;
      if (data) texts.set(entry.namespace, namesFrom(data, currentLanguage));
    });
    return texts;
    // The reads array is rebuilt every render; its results' timestamps are what changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entries, stamp, currentLanguage]);
}

const EMPTY_NAMES: NamespaceFieldNames = {
  labels: new Map(),
  versionNames: [],
  types: new Map(),
  formats: new Map(),
};

const NO_DISPLAY: readonly FieldDisplayEntry[] = [];

/** What a screen needs to draw one block's fields. */
export interface NamespaceFieldDisplay {
  /** The order to draw named fields in; empty while the block is unknown (draw everything). */
  order: readonly string[];
  /** A field's state; `card` for a name the block does not list. */
  showOf: (name: string) => FieldShow;
  unnamedKeys: UnnamedKeys;
  /** The name of the field holding each job; a job no field holds is absent. */
  jobs: ReadonlyMap<FieldJob, string>;
  /** Each field's catalog type and unit by wire name; empty while the version is unread. */
  formats: ReadonlyMap<string, FieldFormat>;
  /** Each field's display name in the user's language; a name the block lacks has none. */
  labels: ReadonlyMap<string, FieldLabel>;
}

/**
 * A namespace's field display settings, read from the block that claims it: the order to draw
 * its named fields in, each field's state and job, the unnamed-keys pick, and each field's
 * format and label. The order is empty until the catalog and the block's live version are read,
 * and for a namespace no block claims; a screen then draws everything and hides nothing.
 */
export function useNamespaceFieldDisplay(namespace: string): NamespaceFieldDisplay {
  const { byNamespace } = useNamespaceCatalog();
  const entry = byNamespace.get(namespace);
  const { versionNames, formats, labels } = useNamespaceFieldNames(entry);
  const fieldDisplay = entry?.fieldDisplay ?? NO_DISPLAY;
  const unnamedKeys = entry?.unnamedKeys ?? 'more';
  return useMemo(
    () => ({
      order: displayOrder(versionNames, fieldDisplay),
      showOf: showOfFrom(fieldDisplay),
      unnamedKeys,
      jobs: jobsFrom(fieldDisplay),
      formats,
      labels,
    }),
    [versionNames, fieldDisplay, unnamedKeys, formats, labels]
  );
}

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
