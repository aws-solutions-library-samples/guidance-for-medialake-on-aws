/**
 * The entity page's relationship region — a spelled-out list until it stops
 * scaling, then a grid that can be searched, sorted and filtered.
 *
 * ## Why two shapes and not one
 *
 * The sentence — "Crewed By  to Mika Sandoval" — is the most readable form this
 * information has, and for a handful of edges it is also the fastest to scan: no
 * column headers to parse, no chrome. A grid at four rows is worse than a list at
 * four rows.
 *
 * It stops being true somewhere around a dozen. Past that the reader wants "show
 * me only the crew", "sort by when this was linked", "find Cobalt" — and a flat
 * list answers none of them. So the region switches at
 * {@link GRID_THRESHOLD} edges, and the sentence SURVIVES the switch as the grid's
 * first column, because losing it would trade readability for capability when the
 * point is to have both.
 *
 * ## Client mode, deliberately
 *
 * `DataGrid`'s server mode does not sort or filter in memory — it renders rows as
 * given and reports sort changes for the consumer to refetch. `GET
 * /entities/{id}/relationships` accepts no sort or filter parameter, so server
 * mode would buy cursor "load more" and leave the sort headers and the search box
 * doing nothing. Client mode over a cursor-COMPLETE read is the combination that
 * actually works, which is why {@link useAllEntityRelationships} walks every page
 * rather than showing the first.
 *
 * The walk is bounded. When the bound is hit the region says so — a grid that
 * offers to sort and filter a silently-capped set is the same lie as a truncated
 * list, dressed better.
 *
 * ## What the grid is NOT given
 *
 * No selection (there is no bulk operation on edges here), and unlink is an
 * explicit button in a cell rather than a row action — a row whose CLICK mutates
 * is banned for these rows, and `DataGrid`'s `RowAction` shape is exactly that.
 *
 * Asset edges are not here at all: they render as cards in the Related Assets row
 * above. This region is entity-to-entity.
 */

import { useMemo } from 'react';
import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { Link2, Trash2 } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid, type DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { useI18n } from '@/i18n';
import type { EntityRelationship, RelationshipTypeOption } from '../api';
import {
  GRID_THRESHOLD,
  toRelationshipRows,
  type RelationshipRowModel,
} from './relationship-region-model';
import { useEntityNameMap } from '../api/relationshipPages';

/** The sentence, used by both shapes so they cannot drift apart. */
function EdgeSentence({
  row,
  showStatus = true,
}: {
  row: RelationshipRowModel;
  /** The grid names the status in its own counterpart column, so its edge cell omits it. */
  showStatus?: boolean;
}) {
  const { t } = useI18n(['entities', 'common']);
  const endpoint =
    row.direction === 'from'
      ? t('RELATIONSHIPS.FROM', { name: row.counterpartName })
      : t('RELATIONSHIPS.TO', { name: row.counterpartName });
  return (
    <span className="min-w-0 truncate" title={`${row.label} ${endpoint}`}>
      <span className="font-medium text-text">{row.label}</span>
      <span className="ml-2 text-sm text-text-secondary">{endpoint}</span>
      {!showStatus ? null : row.counterpartStatus === 'trashed' ? (
        <LinkedStatusBadge status="trashed" label={t('RELATIONSHIPS.IN_TRASH')} />
      ) : row.counterpartStatus === 'gone' ? (
        <LinkedStatusBadge status="gone" label={t('RELATIONSHIPS.GONE')} />
      ) : null}
    </span>
  );
}

/**
 * The counterpart's name, as a link to whatever is on the far end of the edge.
 *
 * The column used to be inert text, which made the table a dead end: a reader looking at
 * twelve edges off an interview could see that Tom Bertram is a participant and had no way
 * to reach him — they had to go back to the graph or search his name. The row already
 * carries `counterpartId` and `counterpartKind`, so the destination is known and nothing
 * new has to be fetched.
 *
 * KIND decides the route, and an unknown/absent id renders plain text rather than a link
 * to nowhere. `counterpartName` falls back to the raw id when the name map has not
 * resolved, so a link is still honest about where it goes.
 *
 * No seek here on purpose: the timed edges are `has-participant` and `contains-interview`
 * off the ASSET, and those already carry their offset on the surfaces that show an asset.
 * A relationship row's job is to reach the entity.
 */
function CounterpartLink({ row }: { row: RelationshipRowModel }) {
  const { t } = useI18n('entities');
  if (row.counterpartId === '') {
    return <span className="text-text-secondary">{row.counterpartName}</span>;
  }
  // A purged entity has nowhere to go: say so instead of linking into a 404.
  if (row.counterpartStatus === 'gone') {
    return (
      <span
        className="truncate italic text-text-secondary"
        data-testid={`relationship-counterpart-${row.relationshipId}`}
        data-status="gone"
        title={row.counterpartName}
      >
        {row.counterpartName}
        <LinkedStatusBadge status="gone" label={t('RELATIONSHIPS.GONE')} />
      </span>
    );
  }
  const target =
    row.counterpartKind === 'asset'
      ? ({ to: '/assets/$assetId', params: { assetId: row.counterpartId } } as const)
      : ({ to: '/metadata/entities/$entityId', params: { entityId: row.counterpartId } } as const);
  return (
    <span className="flex min-w-0 items-center gap-2">
      <Link
        {...target}
        className="truncate text-accent hover:underline"
        data-testid={`relationship-counterpart-${row.relationshipId}`}
        title={row.counterpartName}
      >
        {row.counterpartName}
      </Link>
      {row.counterpartStatus === 'trashed' ? (
        <LinkedStatusBadge status="trashed" label={t('RELATIONSHIPS.IN_TRASH')} />
      ) : null}
    </span>
  );
}

function LinkedStatusBadge({ status, label }: { status: 'trashed' | 'gone'; label: string }) {
  return (
    <span
      className="ml-2 shrink-0 rounded-full border border-[var(--surface-border)] px-1.5 py-0.5 text-xs not-italic text-text-secondary"
      data-testid="linked-status-badge"
      data-status={status}
    >
      {label}
    </span>
  );
}

function UnlinkButton({
  row,
  isPending,
  onUnlink,
}: {
  row: RelationshipRowModel;
  isPending: boolean;
  onUnlink: (relationshipId: string) => void;
}) {
  const { t } = useI18n(['entities', 'common']);
  if (!row.canUnlink) return null;
  return (
    <Button variant="ghost" onPress={() => onUnlink(row.relationshipId)} isDisabled={isPending}>
      <Trash2 className="w-4 h-4 text-danger" />
      <span className="sr-only">{t('RELATIONSHIPS.REMOVE')}</span>
    </Button>
  );
}

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

/** The small-set shape: the sentence, one per line, as the page has always shown. */
function RelationshipList({
  rows,
  isUnlinkPending,
  onUnlink,
}: {
  rows: RelationshipRowModel[];
  isUnlinkPending: boolean;
  onUnlink: (relationshipId: string) => void;
}) {
  return (
    <ul className="space-y-2" data-testid="relationship-list">
      {rows.map((row) => (
        <li
          key={row.relationshipId}
          className={clsx(cardClass, 'flex items-center justify-between gap-3')}
        >
          <EdgeSentence row={row} />
          <UnlinkButton row={row} isPending={isUnlinkPending} onUnlink={onUnlink} />
        </li>
      ))}
    </ul>
  );
}

/** The large-set shape: the same sentence, plus the columns that make it navigable. */
function RelationshipGrid({
  rows,
  isUnlinkPending,
  onUnlink,
}: {
  rows: RelationshipRowModel[];
  isUnlinkPending: boolean;
  onUnlink: (relationshipId: string) => void;
}) {
  const { t } = useI18n(['entities', 'common']);

  const columns = useMemo<DataGridColumnDef<RelationshipRowModel>[]>(
    () => [
      {
        id: 'edge',
        header: t('RELATIONSHIPS.TITLE'),
        // Sorts on the sentence's own reading order: type first, then counterpart.
        accessorFn: (row) => `${row.label} ${row.counterpartName}`,
        cell: ({ row }) => <EdgeSentence row={row.original} showStatus={false} />,
        size: 340,
      },
      {
        id: 'type',
        header: t('RELATIONSHIPS.TYPE'),
        accessorFn: (row) => row.label,
      },
      {
        id: 'direction',
        header: t('RELATIONSHIPS.COLUMN_DIRECTION'),
        accessorFn: (row) =>
          row.direction === 'from'
            ? t('RELATIONSHIPS.DIRECTION_INCOMING')
            : t('RELATIONSHIPS.DIRECTION_OUTGOING'),
      },
      {
        id: 'counterpart',
        header: t('RELATIONSHIPS.COLUMN_COUNTERPART'),
        // The accessor stays the NAME so search, sort and per-column filters keep working
        // on what the reader sees; only the cell rendering changes.
        accessorFn: (row) => row.counterpartName,
        cell: ({ row }) => <CounterpartLink row={row.original} />,
      },
      {
        id: 'created',
        header: t('RELATIONSHIPS.COLUMN_LINKED'),
        accessorFn: (row) => row.createdAt ?? '',
        cell: ({ row }) => (
          <span className="text-text-secondary">
            {row.original.createdAt ? row.original.createdAt.slice(0, 10) : '—'}
          </span>
        ),
      },
      {
        id: 'unlink',
        header: '',
        enableSorting: false,
        size: 56,
        cell: ({ row }) => (
          <UnlinkButton row={row.original} isPending={isUnlinkPending} onUnlink={onUnlink} />
        ),
      },
    ],
    [t, isUnlinkPending, onUnlink]
  );

  const grid = useDataGrid<RelationshipRowModel>({
    gridId: 'entity.relationships',
    columns,
    getRowId: (row) => row.relationshipId,
    data: rows,
    // Search + per-column filters + sorting; NO selection, and no row actions —
    // see the module doc.
    features: { sorting: true, globalFilter: true, columnFilters: true, selection: false },
    'aria-label': t('RELATIONSHIPS.RELATED_ENTITIES'),
  });

  return (
    <div data-testid="relationship-grid">
      <DataGrid controller={grid} />
    </div>
  );
}

export interface RelationshipsRegionProps {
  /** Entity edges only — asset edges belong to the card row above. */
  relationships: EntityRelationship[];
  typesById: Map<string, RelationshipTypeOption>;
  canLink: boolean;
  isLoading: boolean;
  /** The cursor walk hit its cap: the set shown is incomplete. */
  truncated: boolean;
  /** True when asset edges are shown separately, which retitles this region. */
  hasAssetRow: boolean;
  isUnlinkPending: boolean;
  onUnlink: (relationshipId: string) => void;
  onLink: () => void;
}

export function RelationshipsRegion({
  relationships,
  typesById,
  canLink,
  isLoading,
  truncated,
  hasAssetRow,
  isUnlinkPending,
  onUnlink,
  onLink,
}: RelationshipsRegionProps) {
  const { t } = useI18n(['entities', 'common']);
  const useGrid = relationships.length > GRID_THRESHOLD;

  // Both shapes print counterpart NAMES, and the relationship wire carries only ids
  // (`sourceId` / `targetId`) — so both need the map. Gating it on grid mode left the
  // short list, which is the common case, printing raw ids where a name belongs.
  // The gate that remains is the one that holds: an entity with no edges names nothing.
  const { names } = useEntityNameMap(relationships.length > 0);

  const rows = useMemo(
    () => toRelationshipRows(relationships, typesById, names, canLink),
    [relationships, typesById, names, canLink]
  );

  return (
    <section className="space-y-2" data-testid="relationships-region">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-text">
          {hasAssetRow ? t('RELATIONSHIPS.RELATED_ENTITIES') : t('RELATIONSHIPS.TITLE')}
        </h2>
        {canLink ? (
          <Button variant="ghost" onPress={onLink}>
            <Link2 className="w-4 h-4" />
            {t('RELATIONSHIPS.ADD')}
          </Button>
        ) : null}
      </div>

      {isLoading ? (
        <p className="text-sm text-text-secondary">{t('LOADING')}</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('RELATIONSHIPS.EMPTY')}</p>
      ) : useGrid ? (
        <RelationshipGrid rows={rows} isUnlinkPending={isUnlinkPending} onUnlink={onUnlink} />
      ) : (
        <RelationshipList rows={rows} isUnlinkPending={isUnlinkPending} onUnlink={onUnlink} />
      )}

      {/* Stated, never swallowed — see the module doc. */}
      {truncated ? (
        <p className="text-xs text-text-secondary" data-testid="relationship-truncated">
          {t('RELATIONSHIPS.TRUNCATED', { count: rows.length })}
        </p>
      ) : null}
    </section>
  );
}
