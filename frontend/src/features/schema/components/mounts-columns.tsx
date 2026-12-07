/**
 * Columns for a profile's mounts.
 *
 * The path leads because it is where the data lands. `slot` mounts are the exception: their
 * absolute path is DERIVED and read-only, because one slot mount materialises at every mount
 * of its parent block — so there is no single path to show, and the column says which
 * slot it binds to instead of inventing one.
 */

import { Chip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';

import type { SchemaMount } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * A mount plus the block namespace resolved from the catalog.
 *
 * The namespace is resolved into the ROW rather than read through a closure in the cell,
 * and that is load-bearing rather than stylistic. `useDataGrid`'s controller memo depends on
 * the table DATA but not on the columns array, and the TanStack table instance is
 * referentially stable — so a columns array rebuilt when the catalog arrives does not
 * produce a new controller, and the grid goes on rendering the cells it first built. Carrying
 * the namespace in the row means the catalog landing changes `data` identity, which the
 * controller does watch. It also makes the column sortable and searchable by namespace,
 * which a closure could never be.
 */
export type MountRow = SchemaMount & { blockNamespace?: string };

export function buildMountColumns(t: TFn): DataGridColumnDef<MountRow>[] {
  return [
    {
      id: 'path',
      accessorKey: 'path',
      header: t('MOUNTS.COLUMNS.PATH'),
      meta: { width: 'minmax(12rem, 1.6fr)' },
      cell: ({ row }) => {
        const mount = row.original;
        if (mount.kind === 'slot') {
          const label = t('MOUNTS.SLOT_BINDING', { slot: mount.slotName ?? '' });
          return (
            <div className="flex min-w-0 flex-col">
              <span className="truncate font-mono text-sm text-text" title={label}>
                {label}
              </span>
              <span className="text-[11px] text-text-secondary">{t('MOUNTS.SLOT_DERIVED')}</span>
            </div>
          );
        }
        // An EMPTY path is the root mount, not missing data: the block contributes its
        // properties to the instance's own object (it compiles to `allOf` + root closure
        // rather than a `$ref` under `properties`), so a field's full path there is just
        // its name. Rendering it as an em dash would read as absent.
        if (!mount.path) {
          return (
            <div className="flex min-w-0 flex-col">
              <span className="truncate text-sm text-text" title={t('MOUNTS.ROOT_PATH')}>
                {t('MOUNTS.ROOT_PATH')}
              </span>
              <span className="text-[11px] text-text-secondary">{t('MOUNTS.ROOT_HINT')}</span>
            </div>
          );
        }
        return (
          <span className="truncate font-mono text-sm text-text" title={mount.path}>
            {mount.path}
          </span>
        );
      },
    },
    {
      id: 'block',
      accessorKey: 'blockNamespace',
      header: t('MOUNTS.COLUMNS.BLOCK'),
      meta: { width: 'minmax(11rem, 1.4fr)' },
      cell: ({ row }) => {
        const mount = row.original;
        // The namespace is what an author recognises; the id is what the record stores. When
        // the block is not in the loaded catalog (another tenant's, or archived) the id is
        // shown rather than a blank, because a mount pointing at something unresolvable is
        // exactly the case worth seeing.
        const namespace = mount.blockNamespace;
        return (
          <div className="flex min-w-0 flex-col">
            <span
              className="truncate font-mono text-xs text-text"
              title={namespace ?? mount.blockId}
            >
              {namespace ?? mount.blockId}
            </span>
            <span className="font-mono text-[11px] text-text-secondary">
              {t('MAJORS.MAJOR_LABEL', { major: mount.major })}
            </span>
          </div>
        );
      },
    },
    {
      id: 'cardinality',
      accessorKey: 'cardinality',
      header: t('MOUNTS.COLUMNS.CARDINALITY'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <Chip size="sm" variant="soft">
          {row.original.cardinality === 'many'
            ? t('MOUNTS.CARDINALITY_MANY')
            : t('MOUNTS.CARDINALITY_ONE')}
        </Chip>
      ),
    },
    {
      id: 'purposes',
      accessorKey: 'purposes',
      header: t('MOUNTS.COLUMNS.PURPOSES'),
      meta: { align: 'center', width: 144 },
      cell: ({ row }) => {
        const purposes = row.original.purposes ?? [];
        // Empty is a deliberate answer — every rendition — not missing data.
        if (purposes.length === 0) {
          return <span className="text-xs text-text-secondary">{t('MOUNTS.PURPOSES_ALL')}</span>;
        }
        return <span className="text-xs text-text-secondary">{purposes.join(', ')}</span>;
      },
    },
    {
      id: 'required',
      accessorKey: 'required',
      header: t('MOUNTS.COLUMNS.REQUIRED'),
      meta: { align: 'center', width: 104 },
      cell: ({ row }) =>
        row.original.required ? (
          <Chip size="sm" variant="warning">
            {t('COMMON.YES')}
          </Chip>
        ) : (
          <span className="text-xs text-text-secondary">{t('COMMON.NO')}</span>
        ),
    },
    {
      id: 'tightenings',
      header: t('MOUNTS.COLUMNS.TIGHTENINGS'),
      enableSorting: false,
      meta: { align: 'center', width: 118 },
      cell: ({ row }) => {
        const count = Object.keys(row.original.tightenings ?? {}).length;
        if (count === 0) return <span className="text-text-secondary">—</span>;
        return (
          <Chip size="sm" variant="primary" title={JSON.stringify(row.original.tightenings)}>
            {t('MOUNTS.TIGHTENING_COUNT', { count })}
          </Chip>
        );
      },
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('MOUNTS.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null,
    },
  ];
}
