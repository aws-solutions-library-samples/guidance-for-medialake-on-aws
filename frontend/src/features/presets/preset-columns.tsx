/**
 * Column definitions for the node-preset library grid.
 *
 * Follows the repo's grid convention: a `build*Columns(t)` factory memoized at the
 * call site, sortability declared through `meta.sortField` alone.
 *
 * The `sortField` values are the API's snake_case names and are typed against
 * {@link PresetSortField}, which mirrors the gateway's sort allowlist. A field the
 * gateway does not accept would not fail loudly — the server falls back to its
 * default order — so the column that offers the affordance is the right place to
 * pin the contract. Columns with NO `sortField` are deliberately unsortable
 * server-side: `status` because "deprecated" is a filter axis rather than an indexed
 * sort key, `sunsetAt` because the gateway's allowlist has no entry for it, and
 * `tags` because a multi-value field has no single ordering key.
 *
 * @module features/presets/preset-columns
 */

import { PresetNameCell } from './PresetNameCell';
import { Badge, Chip } from '@/shared/components/ui/primitives';
import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type {
  NodePreset,
  PresetOrigin,
  PresetSortField,
} from '@/features/workflow-canvas/api/presetTypes';
import { sunsetState } from '@/features/workflow-canvas/api/presetTypes';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/** Badge colour per authoring plane. Mirrors the in-canvas picker. */
const ORIGIN_BADGE: Record<PresetOrigin, 'primary' | 'success' | 'default'> = {
  system: 'primary',
  platform: 'success',
  tenant: 'default',
};

/**
 * Measured row height at compact density: two lines (name + description) plus the
 * row padding. Fed to the virtualizer as a starting estimate only — it measures
 * each rendered row and corrects itself, so this just has to be close enough that
 * the initial scrollbar is not visibly wrong.
 */
export const PRESET_ROW_ESTIMATE = 52;

/** Composite row identity: preset ids are unique per node, not globally. */
export function presetRowId(preset: NodePreset): string {
  return `${preset.nodeId}:${preset.presetId}`;
}

/**
 * The version a row reports depends on its plane, and the two are different
 * concepts rather than two spellings of one:
 *
 * - `tenant` presets are mutable, so they carry a monotonic `revision` counter;
 * - `system`/`platform` presets are immutable and versioned, so they carry the
 *   latest published SemVer.
 *
 * Rendering `revision` for a shared preset (or vice versa) would show a number that
 * means nothing on that plane.
 */
function versionLabel(preset: NodePreset, t: TFn): string {
  if (preset.origin === 'tenant') {
    return t('PRESETS.PROVENANCE.REVISION', { revision: preset.revision });
  }
  return preset.latestVersion
    ? t('PRESETS.PROVENANCE.VERSION', { version: preset.latestVersion })
    : '—';
}

export function buildPresetColumns(t: TFn): DataGridColumnDef<NodePreset>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('PRESETS.MANAGEMENT.COLUMN_NAME'),
      meta: { sortField: 'name' satisfies PresetSortField, width: 320 },
      cell: ({ row }) => <PresetNameCell preset={row.original} />,
    },
    {
      id: 'nodeId',
      accessorKey: 'nodeId',
      header: t('PRESETS.MANAGEMENT.COLUMN_NODE'),
      meta: { sortField: 'node_id' satisfies PresetSortField, width: 200 },
      cell: ({ row }) => (
        <span className="font-mono text-xs text-text-secondary" title={row.original.nodeId}>
          {row.original.nodeId}
        </span>
      ),
    },
    {
      id: 'origin',
      accessorKey: 'origin',
      header: t('PRESETS.MANAGEMENT.COLUMN_ORIGIN'),
      meta: { sortField: 'origin' satisfies PresetSortField, align: 'center', width: 128 },
      cell: ({ row }) => (
        <Badge variant={ORIGIN_BADGE[row.original.origin]}>
          {t(`PRESETS.ORIGIN.${row.original.origin.toUpperCase()}`)}
        </Badge>
      ),
    },
    {
      id: 'version',
      header: t('PRESETS.MANAGEMENT.COLUMN_VERSION'),
      // Sorts on `revision`, which only tenant presets carry — shared presets sort
      // together at the datastore default rather than by their SemVer, because a
      // SemVer string does not sort lexicographically (2.10.0 < 2.9.0). Offering
      // the affordance is still right: the common case is a tenant-scoped library.
      meta: { sortField: 'revision' satisfies PresetSortField, align: 'center', width: 128 },
      cell: ({ row }) => (
        <span className="whitespace-nowrap text-xs text-text-secondary">
          {versionLabel(row.original, t)}
        </span>
      ),
    },
    {
      id: 'tags',
      accessorKey: 'tags',
      header: t('PRESETS.MANAGEMENT.COLUMN_TAGS'),
      // Unsortable by design: a multi-value field has no single ordering key.
      // Filtering by tag is the useful operation and lives in the filter bar.
      enableHiding: true,
      meta: { width: 200 },
      cell: ({ row }) =>
        row.original.tags.length === 0 ? (
          <span className="text-text-secondary">—</span>
        ) : (
          <div className="flex flex-wrap gap-1">
            {row.original.tags.slice(0, 3).map((tag) => (
              <Chip key={tag} size="sm" color="default">
                {tag}
              </Chip>
            ))}
            {row.original.tags.length > 3 && (
              <span className="text-xs text-text-secondary">+{row.original.tags.length - 3}</span>
            )}
          </div>
        ),
    },
    {
      id: 'status',
      header: t('PRESETS.MANAGEMENT.COLUMN_STATUS'),
      // No `sortField`: `deprecated` is a boolean filter axis, not a sort key, and
      // the gateway's allowlist does not include it. Declaring one would render a
      // sort affordance the server silently ignores.
      meta: { align: 'center', width: 128 },
      // Ordered most-severe first. A sunset outranks "read-only" but not
      // "deprecated": once a preset is withdrawn, when it was going to be withdrawn
      // stops being the reader's problem. An ELAPSED sunset on a still-live preset is
      // its own state and reads as a warning, because it means the preset is past its
      // stated support date and nothing withdrew it — nothing runs on a schedule to.
      cell: ({ row }) => {
        const sunset = sunsetState(row.original);
        if (row.original.deprecated) {
          return (
            <Chip size="sm" color="warning">
              {t('PRESETS.MANAGEMENT.DEPRECATED_BADGE')}
            </Chip>
          );
        }
        if (sunset !== 'none') {
          return (
            <Chip size="sm" color={sunset === 'elapsed' ? 'danger' : 'warning'}>
              {t(
                sunset === 'elapsed'
                  ? 'PRESETS.MANAGEMENT.SUNSET_ELAPSED_BADGE'
                  : 'PRESETS.MANAGEMENT.SUNSET_BADGE'
              )}
            </Chip>
          );
        }
        if (row.original.origin === 'system') {
          return (
            <Chip size="sm" color="default">
              {t('PRESETS.MANAGEMENT.READ_ONLY_BADGE')}
            </Chip>
          );
        }
        return (
          <span className="text-xs text-text-secondary">
            {t('PRESETS.MANAGEMENT.STATUS_ACTIVE')}
          </span>
        );
      },
    },
    {
      id: 'sunsetAt',
      accessorFn: (r) => r.sunsetAt ?? '',
      header: t('PRESETS.MANAGEMENT.COLUMN_SUNSET'),
      // Hidden by default and unsortable: the gateway's sort allowlist has no
      // `sunset_at` entry, and on most libraries the column is entirely empty. It
      // exists so that when a catalog owner IS working through announcements, the
      // dates are visible side by side rather than one drawer at a time.
      enableHiding: true,
      meta: { align: 'center', width: 168 },
      cell: ({ row }) =>
        row.original.sunsetAt ? (
          renderDateCell(row.original.sunsetAt, 'text-xs')
        ) : (
          <span className="text-xs text-text-secondary">—</span>
        ),
    },
    {
      id: 'updatedAt',
      accessorFn: (r) => r.updatedAt,
      header: t('PRESETS.MANAGEMENT.COLUMN_UPDATED'),
      meta: { sortField: 'updated_at' satisfies PresetSortField, align: 'center', width: 168 },
      cell: ({ row }) => renderDateCell(row.original.updatedAt, 'text-xs'),
    },
    {
      id: 'createdAt',
      accessorFn: (r) => r.createdAt,
      header: t('PRESETS.MANAGEMENT.COLUMN_CREATED'),
      // Hidden by default — "updated" is the column people scan; creation date is
      // an opt-in via the column manager, whose choice persists per user.
      enableHiding: true,
      meta: { sortField: 'created_at' satisfies PresetSortField, align: 'center', width: 168 },
      cell: ({ row }) => renderDateCell(row.original.createdAt, 'text-xs'),
    },
  ];
}
