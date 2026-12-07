/**
 * Columns for the Field catalog.
 *
 * A `buildXColumns(t)` factory rather than a module constant, because headers are
 * translated and `t` is only available inside a component.
 *
 * **Name, id and type declare `meta.sortField`** — the keys `GET /schemas/fields?sort=`
 * accepts. Every other column derives as unsortable in the grid's server mode: a sortable
 * header the server cannot honour would order only the rows already loaded.
 *
 * Widths are explicit because the grid uses `table-layout: fixed`: text columns take
 * `minmax(<min>, Nfr)` and everything else a fixed pixel width. The minimum is what keeps the
 * identifying column on screen on a phone — the table grows past the viewport and scrolls
 * horizontally rather than squeezing that column to nothing.
 */

import { Chip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';

import type { CapabilityFloor, SchemaField } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * The capability floor as four short letters.
 *
 * **Glyphs rather than spelled-out chips, and that is a measurement rather than a taste.**
 * Four `Chip size="sm"` labels reading Editable/Searchable/Filterable/Sortable measure
 * **284px** in one row (61 + 80 + 68 + 63 plus padding and gaps) against the 128px this
 * column gets. The grid's other fixed columns already claim 644px, and the usable grid width
 * is 781px at a 1024px viewport and 1037px at 1280px — so a 284px capability column would
 * leave 137px at 1024 for the field name and nothing at all for anything else. Wrapping the
 * chips 2×2 fits in 145px but doubles the row height, which gives back the vertical space
 * removing the id line just bought. Spelled-out chips only stop competing with the name
 * column above roughly a 1600px viewport, so they cannot be the single rendering.
 *
 * Rendered as one glyph row rather than four boolean columns for a second reason: the floor
 * is read as a SET ("is this searchable *and* filterable?"), and four columns would spend
 * most of the table's width restating the same word. Each letter carries a `title` with the
 * spelled-out capability and Yes/No, so the meaning is one hover away without a legend, and
 * an unset capability stays visible but dimmed rather than being dropped — an absent letter
 * and a false one must not look the same.
 *
 * A render FUNCTION rather than a component, for the same reason `renderDateCell` in the
 * grid's own column helpers is one: a component declared beside a non-component export makes
 * react-refresh warn on every other export in the file.
 */
function renderCapabilityFloor(floor: CapabilityFloor, t: TFn) {
  const entries: Array<[keyof CapabilityFloor, string, string]> = [
    ['editable', 'E', t('FIELDS.CAPABILITY.EDITABLE')],
    ['searchable', 'S', t('FIELDS.CAPABILITY.SEARCHABLE')],
    ['filterable', 'F', t('FIELDS.CAPABILITY.FILTERABLE')],
    ['sortable', 'O', t('FIELDS.CAPABILITY.SORTABLE')],
  ];
  return (
    <div className="flex items-center justify-center gap-1">
      {entries.map(([key, letter, label]) => {
        const on = Boolean(floor?.[key]);
        return (
          <span
            key={key}
            title={`${label}: ${on ? t('COMMON.YES') : t('COMMON.NO')}`}
            className={
              on
                ? 'inline-flex h-5 w-5 items-center justify-center rounded bg-primary/15 text-[10px] font-semibold text-primary'
                : 'inline-flex h-5 w-5 items-center justify-center rounded bg-surface/50 text-[10px] font-semibold text-text-secondary opacity-40'
            }
          >
            {letter}
          </span>
        );
      })}
    </div>
  );
}

export function buildFieldColumns(t: TFn): DataGridColumnDef<SchemaField>[] {
  return [
    {
      id: 'displayName',
      accessorFn: (field) => field.displayName || field.fieldId,
      header: t('FIELDS.COLUMNS.NAME'),
      meta: { width: 'minmax(14rem, 1.8fr)', sortField: 'displayName' },
      cell: ({ row }) => {
        const field = row.original;
        const label = field.displayName || field.fieldId;
        return (
          <span className="truncate font-medium text-text" title={label}>
            {label}
          </span>
        );
      },
    },
    {
      // The id is what a block reference actually carries, so it stays REACHABLE — but as
      // its own column, hidden by default and reinstatable from the column manager. A
      // `fld-` uuid measures ~315px of text, which is why it only ever fit as a second line
      // under the name; a two-line cell cost every row vertical space to show a value that
      // is read rarely and copied, not scanned. Search still matches it either way.
      id: 'fieldId',
      accessorKey: 'fieldId',
      header: t('FIELDS.COLUMNS.ID'),
      meta: { width: 360, sortField: 'fieldId' },
      cell: ({ row }) => (
        <span
          className="truncate font-mono text-xs text-text-secondary"
          title={row.original.fieldId}
        >
          {row.original.fieldId}
        </span>
      ),
    },
    {
      // Hidden by default because it is empty for every PLATFORM field and will stay that
      // way until the catalog carries one: `_f()` in `domain/catalog.py` takes no
      // description and `seed_v2_catalog` writes `description=""` outright. Only a
      // tenant-authored field can have one today, so shown by default this would be a
      // column of em dashes taking the widest slice of the table.
      id: 'description',
      accessorKey: 'description',
      header: t('FIELDS.COLUMNS.DESCRIPTION'),
      meta: { width: 'minmax(10rem, 1.6fr)' },
      cell: ({ row }) => {
        const description = row.original.description?.trim();
        if (!description) return <span className="text-text-secondary">—</span>;
        return (
          <span className="truncate text-sm text-text-secondary" title={description}>
            {description}
          </span>
        );
      },
    },
    {
      id: 'type',
      accessorKey: 'type',
      header: t('FIELDS.COLUMNS.TYPE'),
      meta: { width: 120, sortField: 'type' },
      cell: ({ row }) => (
        <span className="font-mono text-xs text-text-secondary">{row.original.type}</span>
      ),
    },
    {
      id: 'capabilityFloor',
      header: t('FIELDS.COLUMNS.CAPABILITIES'),
      enableSorting: false,
      // 128px, not 120: the uppercase header measures exactly 120px including the cell's
      // 32px of padding, so 120 would ellipsis on the boundary.
      meta: { align: 'center', width: 128, ariaLabel: t('FIELDS.COLUMNS.CAPABILITIES') },
      cell: ({ row }) => renderCapabilityFloor(row.original.capabilityFloor, t),
    },
    {
      id: 'origin',
      accessorKey: 'origin',
      header: t('FIELDS.COLUMNS.ORIGIN'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <Chip size="sm" variant={row.original.origin === 'system' ? 'accent' : 'soft'}>
          {row.original.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
        </Chip>
      ),
    },
    {
      id: 'immutable',
      accessorKey: 'immutable',
      header: t('FIELDS.COLUMNS.STATE'),
      meta: { align: 'center', width: 132 },
      cell: ({ row }) => {
        const field = row.original;
        // Referenced-by count is the REASON a field is frozen, so the two are one cell:
        // "Frozen" on its own invites "by what?", and the answer is always this number.
        if (!field.immutable) {
          return (
            <Chip size="sm" variant="success">
              {t('FIELDS.STATE_DRAFTABLE')}
            </Chip>
          );
        }
        const count = field.referencedByPublishedMajors?.length ?? 0;
        return (
          <Chip size="sm" variant="warning" title={t('FIELDS.STATE_FROZEN_HINT', { count })}>
            {t('FIELDS.STATE_FROZEN')}
          </Chip>
        );
      },
    },
    {
      id: 'unit',
      accessorKey: 'unit',
      header: t('FIELDS.COLUMNS.UNIT'),
      meta: { align: 'center', width: 90 },
      cell: ({ row }) =>
        row.original.unit ? (
          <span className="text-xs text-text-secondary">{row.original.unit}</span>
        ) : (
          <span className="text-text-secondary">—</span>
        ),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('FIELDS.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null, // RowActions are injected by the grid when provided.
    },
  ];
}
