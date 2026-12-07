/**
 * Vector index registry table — data-grid column definitions.
 *
 * The columns are the vector space's IDENTITY, not a selection of interesting
 * fields. A vector index is identified by (modality, representation, granularity)
 * plus its geometry — that triple is why a query vector from one index must never
 * be matched against another — so those are the columns, in that order, followed
 * by the store that holds it.
 *
 * Every label reuses a key that already shipped in both locales:
 * `INDEXES.MODALITY.*` (VIDEO/IMAGE/AUDIO/TEXT), `INDEXES.STORAGE.*`
 * (OPENSEARCH/S3_VECTOR) and `INDEXES.METRIC.*` (L2/COSINE/EUCLIDEAN) were all
 * present before anything rendered them, which is the same tell the search-index
 * grid left: this metadata was always meant to be visible.
 *
 * No column declares `meta.sortField`. `GET /indexes/vector-indexes` takes
 * modality/representation/granularity filters and a cursor, with no sort
 * parameter, so a sort header could only reorder the current page. The registry
 * arrives in `ordinal` order — the declaration order — which is the order an
 * operator comparing it against the source will expect.
 */

import { Chip } from '@/shared/components/ui/primitives';
import type { ChipVariant } from '@/shared/components/ui/primitives/Chip';

import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { IndexStatus, Modality, Representation, VectorIndex } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

const statusVariant: Record<IndexStatus, ChipVariant> = {
  active: 'success',
  pending: 'warning',
  creating: 'warning',
  failed: 'danger',
  deactivated: 'default',
  deleting: 'warning',
  deleted: 'default',
};

const statusLabel: Record<IndexStatus, string> = {
  active: 'INDEXES.STATUS.ACTIVE',
  pending: 'INDEXES.STATUS.PENDING',
  creating: 'INDEXES.STATUS.CREATING',
  failed: 'INDEXES.STATUS.FAILED',
  deactivated: 'INDEXES.STATUS.DEACTIVATED',
  deleting: 'INDEXES.STATUS.DELETING',
  deleted: 'INDEXES.STATUS.DELETED',
};

const modalityLabel: Record<Modality, string> = {
  video: 'INDEXES.MODALITY.VIDEO',
  image: 'INDEXES.MODALITY.IMAGE',
  audio: 'INDEXES.MODALITY.AUDIO',
  text: 'INDEXES.MODALITY.TEXT',
};

const representationLabel: Record<Representation, string> = {
  visual: 'INDEXES.REPRESENTATION.VISUAL',
  audio: 'INDEXES.REPRESENTATION.AUDIO',
  speech: 'INDEXES.REPRESENTATION.SPEECH',
  text: 'INDEXES.REPRESENTATION.TEXT',
  multimodal: 'INDEXES.REPRESENTATION.MULTIMODAL',
};

export function buildVectorIndexColumns(t: TFn): DataGridColumnDef<VectorIndex>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('INDEXES.COLUMNS.NAME'),
      meta: { width: 'minmax(0, 2fr)' },
      cell: ({ row }) => (
        <div className="flex min-w-0 flex-col">
          <span
            className="block truncate font-medium text-[var(--color-text)]"
            title={row.original.name}
          >
            {row.original.name}
          </span>
          {/* The slug is the ROUTE ALIAS a search profile's channel pins, so it is
              the identifier an operator correlates a search plan against — worth
              showing under the human name rather than instead of it. */}
          <span
            className="block truncate font-mono text-xs text-[var(--color-text-tertiary)]"
            title={row.original.slug}
          >
            {row.original.slug}
          </span>
        </div>
      ),
    },
    {
      id: 'description',
      accessorKey: 'description',
      header: t('INDEXES.COLUMNS.DESCRIPTION'),
      meta: { width: 'minmax(0, 3fr)' },
      cell: ({ row }) =>
        row.original.description ? (
          <span
            className="block truncate text-[var(--color-text-secondary)]"
            title={row.original.description}
          >
            {row.original.description}
          </span>
        ) : (
          <span className="text-[var(--color-text-tertiary)]">—</span>
        ),
    },
    {
      id: 'modality',
      accessorKey: 'modality',
      header: t('INDEXES.COLUMNS.MODALITY'),
      meta: { align: 'center', width: 110 },
      // What the source media IS. Distinct from representation, and the pair is
      // what the search side resolves a router modality from: `video` + `text` is
      // a transcript, `text` + `text` is a document's own words.
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {t(modalityLabel[row.original.modality] ?? row.original.modality)}
        </span>
      ),
    },
    {
      id: 'representation',
      accessorKey: 'representation',
      header: t('INDEXES.COLUMNS.REPRESENTATION'),
      meta: { align: 'center', width: 130 },
      cell: ({ row }) => (
        <Chip size="sm" variant="default">
          {t(representationLabel[row.original.representation] ?? row.original.representation)}
        </Chip>
      ),
    },
    {
      id: 'granularity',
      accessorKey: 'granularity',
      header: t('INDEXES.COLUMNS.GRANULARITY'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {/* Localised, not the raw enum. The wire values are `asset|segment|frame|region`
              and rendering them directly put lowercase enum values in a user-facing column
              and left it untranslated in French. `defaultValue` degrades an unmapped
              server value to ITSELF rather than to a visible `INDEXES.GRANULARITY.X` key —
              the vocabulary is server-owned and can gain a member without this table. */}
          {t(`INDEXES.GRANULARITY.${(row.original.granularity ?? '').toUpperCase()}`, {
            defaultValue: row.original.granularity ?? '',
          })}
        </span>
      ),
    },
    {
      id: 'dimension',
      header: t('INDEXES.COLUMNS.DIMENSIONS'),
      meta: { align: 'center', width: 120 },
      // Width plus metric together, because neither is meaningful alone: two
      // 512-wide indexes with different metrics are still incomparable spaces.
      cell: ({ row }) => {
        const { dimension, similarityMetric } = row.original.geometry;
        const metricKey = `INDEXES.METRIC.${(similarityMetric ?? '').toUpperCase()}`;
        return (
          <span className="text-[var(--color-text-secondary)] tabular-nums">
            {dimension}
            {similarityMetric ? (
              <span className="ml-1 text-xs text-[var(--color-text-tertiary)]">{t(metricKey)}</span>
            ) : null}
          </span>
        );
      },
    },
    {
      id: 'backend',
      accessorKey: 'backend',
      header: t('INDEXES.COLUMNS.STORAGE'),
      meta: { align: 'center', width: 140 },
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {row.original.backend === 'opensearch'
            ? t('INDEXES.STORAGE.OPENSEARCH')
            : t('INDEXES.STORAGE.S3_VECTOR')}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('INDEXES.COLUMNS.STATUS'),
      meta: { align: 'center', width: 120 },
      cell: ({ row }) => (
        <Chip size="sm" variant={statusVariant[row.original.status] ?? 'default'}>
          {t(statusLabel[row.original.status] ?? 'INDEXES.STATUS.PENDING')}
        </Chip>
      ),
    },
  ];
}
