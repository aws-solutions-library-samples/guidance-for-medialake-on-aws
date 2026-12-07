/**
 * Catalog table columns.
 *
 * Two typographic rules are enforced here rather than left to each cell:
 *
 * * **Mono is for things a user copies or matches against an API response** —
 *   versions and identifiers. Entry names, descriptions and category labels are
 *   prose and are never set in mono.
 * * **A cell with nothing to show renders an em-dash a screen reader hears as
 *   "none"** — never blank, and never a bare dash.
 *
 * Deprecated de-emphasis is applied here too, and applied **only to decoration**:
 * chips drop to 60% opacity, text switches to the secondary token at *full*
 * opacity. Dimming a text node fails contrast (secondary at 60% measures 2.48),
 * which is why the two treatments are different mechanisms rather than one
 * wrapper opacity on the row.
 *
 * Tags are a column (sortable, like the axes it sits beside) rather than a facet
 * dropdown: the filter bar's remit shrank to the axes that are not visible as
 * columns, and tags moved into the table with content type, kind and category.
 *
 * Sorting is server-side: a column declares its `CatalogSort` axis as
 * `meta.sortField`, and the header click refetches rather than reordering the
 * loaded window. That one declaration also decides whether the column is sortable
 * at all — `useDataGrid` derives `enableSorting` from it in server mode — so a
 * header can no longer offer a sort that maps to nothing, and an axis cannot be
 * left unreachable. It replaces a `COLUMN_SORT` lookup table that had to agree
 * with per-column `enableSorting` flags by hand.
 */
import { clsx } from 'clsx';

import { Chip } from '@/shared/components/ui/primitives';
import { renderDateCell } from '@/shared/components/ui/data-grid';
import { formatReleaseDate } from '@/shared/utils';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';

import { deemphasisClasses } from '../config/catalogBadges';
import { entryVersion, resourceTotal } from '../types';
import type { CatalogEntry, CatalogSort } from '../types';
import { CatalogBadges, EmptyCell } from './CatalogBadges';
import { toKeySegment } from '@/i18n/keySegment';

/**
 * The server sort axis for the `published` column.
 *
 * Its natural direction is desc (newest first); the header toggle always sends an
 * explicit `order`, so both directions stay reachable. Exported only so the page's
 * default-sort comparison and the column tests can name it without restating the
 * string — every other axis is declared inline as `meta.sortField`.
 */
export const PUBLISHED_SORT_AXIS = 'recent' satisfies CatalogSort;

/** How many kind chips render before the overflow count. */
const KIND_CHIP_LIMIT = 2;

/** How many tag chips render before the overflow count. */
const TAG_CHIP_LIMIT = 3;

type Translate = (key: string, options?: Record<string, unknown>) => string;

/**
 * Decoration opacity for a row.
 *
 * Returns a class for *decoration only*; the text treatment comes from the same
 * helper's `text` half, which is a colour-token change rather than an opacity one.
 */
function decorationClass(entry: CatalogEntry): string {
  return deemphasisClasses(entry).decoration;
}

export function buildCatalogColumns(t: Translate): DataGridColumnDef<CatalogEntry>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('templates:CATALOG.COLUMNS.NAME'),
      cell: ({ row }) => {
        const entry = row.original;
        return (
          <div className="min-w-0">
            {/* Full opacity in both cases; only the colour token changes. */}
            <div className={clsx('truncate font-medium', deemphasisClasses(entry).text)}>
              {entry.name}
            </div>
            {entry.description ? (
              <div className="text-text-secondary truncate text-xs">{entry.description}</div>
            ) : null}
          </div>
        );
      },
      // No declared width, deliberately. Under the grid's `table-layout: fixed` an
      // undeclared column becomes `minmax(0, 1fr)`, so Name takes whatever the
      // sized columns leave and grows with the viewport. Pinned at 300px it was the
      // most cramped column on the table while seven chip-and-date columns each
      // took 171px — and it is the only cell carrying two lines of text.
      meta: { sortField: 'name' satisfies CatalogSort },
    },
    {
      id: 'contentType',
      // Accessor present ONLY to make the header interactive. TanStack's
      // `getCanSort()` is `enableSorting && table.enableSorting && !!accessorFn`,
      // so a display column (custom cell, no accessor) can never sort however
      // loudly it declares `meta.sortField` — the affordance renders and the click
      // handler no-ops. The returned value never orders anything: server mode sets
      // `manualSorting` and installs no sorted row model, so ordering is entirely
      // the backend's via `meta.sortField`.
      accessorFn: (row) => row.docType,
      header: t('templates:CATALOG.COLUMNS.CONTENT_TYPE'),
      cell: ({ row }) => (
        <Chip size="sm" variant="soft" className={decorationClass(row.original)}>
          {t(`templates:CATALOG.DOC_TYPE.${toKeySegment(row.original.docType)}`, {
            defaultValue: row.original.docType,
          })}
        </Chip>
      ),
      meta: { width: 120, sortField: 'content_type' satisfies CatalogSort },
    },
    {
      id: 'kind',
      // Accessor only to make the header interactive — see `contentType`.
      accessorFn: (row) => row.kind,
      header: t('templates:CATALOG.COLUMNS.KIND'),
      cell: ({ row }) => {
        const kinds = row.original.kind ?? [];
        if (kinds.length === 0) return <EmptyCell />;
        const shown = kinds.slice(0, KIND_CHIP_LIMIT);
        const overflow = kinds.length - shown.length;
        return (
          <div className={clsx('flex flex-wrap items-center gap-1', decorationClass(row.original))}>
            {shown.map((kind) => (
              <Chip key={kind} size="sm" variant="primary">
                {kind}
              </Chip>
            ))}
            {overflow > 0 ? (
              <span className="text-text-secondary text-xs tabular-nums">{`+${overflow}`}</span>
            ) : null}
          </div>
        );
      },
      meta: { width: 150, sortField: 'kind' satisfies CatalogSort },
    },
    {
      id: 'category',
      accessorKey: 'category',
      header: t('templates:CATALOG.COLUMNS.CATEGORY'),
      cell: ({ row }) =>
        row.original.category ? (
          <span className="text-text-secondary text-sm">{row.original.category}</span>
        ) : (
          <EmptyCell />
        ),
      meta: { width: 140, sortField: 'category' satisfies CatalogSort },
    },
    {
      id: 'tags',
      // Accessor only to make the header interactive — see `contentType`.
      accessorFn: (row) => row.tags,
      header: t('templates:CATALOG.COLUMNS.TAGS'),
      cell: ({ row }) => {
        const tags = row.original.tags ?? [];
        if (tags.length === 0) return <EmptyCell />;
        const shown = tags.slice(0, TAG_CHIP_LIMIT);
        const overflow = tags.length - shown.length;
        return (
          <div className={clsx('flex flex-wrap items-center gap-1', decorationClass(row.original))}>
            {shown.map((tag) => (
              <Chip key={tag} size="sm" variant="soft">
                {tag}
              </Chip>
            ))}
            {overflow > 0 ? (
              <span className="text-text-secondary text-xs tabular-nums">{`+${overflow}`}</span>
            ) : null}
          </div>
        );
      },
      meta: { width: 180, sortField: 'tags' satisfies CatalogSort },
    },
    {
      id: 'version',
      // Accessor only to make the header interactive — see `contentType`.
      accessorFn: (row) => entryVersion(row),
      header: t('templates:CATALOG.COLUMNS.VERSION'),
      cell: ({ row }) => {
        const version = entryVersion(row.original);
        if (!version) return <EmptyCell />;
        return (
          <Chip
            size="sm"
            variant="soft"
            // Mono: a version is matched against an API response, not read as prose.
            className={clsx('font-mono tabular-nums', decorationClass(row.original))}
          >
            {version}
          </Chip>
        );
      },
      meta: { width: 104, sortField: 'version' satisfies CatalogSort },
    },
    {
      id: 'published',
      // Accessor only to make the header interactive — see `contentType`.
      accessorFn: (row) => row.releasedAt,
      header: t('templates:CATALOG.COLUMNS.PUBLISHED'),
      cell: ({ row }) => {
        const releasedAt = row.original.releasedAt;
        // `EmptyCell` rather than letting `renderDateCell` handle absence: the
        // shared helper's empty branch is a bare em-dash, and a dash on its own
        // fails contrast as informational text, so this surface carries the
        // meaning in sr-only text and hides the dash. Lifting that into
        // the shared helper needs a translated label threaded into what is
        // currently a plain function, so it stays here for now.
        if (!releasedAt) return <EmptyCell />;
        // Not `renderDateCell`: a release date is a calendar day, not an
        // instant. The shared cell renders instants in the viewer's zone, which puts
        // a midnight-UTC day on the previous evening for anyone west of UTC.
        return (
          <span
            className={clsx(
              'whitespace-nowrap text-sm text-text-secondary',
              decorationClass(row.original)
            )}
          >
            {formatReleaseDate(releasedAt)}
          </span>
        );
      },
      meta: { width: 116, sortField: 'recent' satisfies CatalogSort },
    },
    {
      id: 'integrations',
      header: t('templates:CATALOG.COLUMNS.INTEGRATIONS'),
      cell: ({ row }) => {
        const integrations = row.original.requiredIntegrations ?? [];
        if (integrations.length === 0) return <EmptyCell />;
        return (
          <div className={clsx('flex flex-wrap items-center gap-1', decorationClass(row.original))}>
            {integrations.map((provider) => (
              <Chip key={provider} size="sm" variant="default">
                {provider}
              </Chip>
            ))}
          </div>
        );
      },
      meta: { width: 160 },
    },
    {
      id: 'configuration',
      header: t('templates:CATALOG.COLUMNS.CONFIGURATION'),
      cell: ({ row }) => {
        // Server-derived, never recomputed here: a declaration with no default is
        // required whether or not it says so, and that rule lives in
        // `domain.manifests.effective_required`. A second copy in the client would be a
        // second answer to "must I supply this".
        const required = row.original.requiredVariables ?? [];
        if (required.length === 0) return <EmptyCell />;
        return (
          <div className={clsx('flex flex-wrap items-center gap-1', decorationClass(row.original))}>
            {required.map((name) => (
              // Mono, and verbatim: a variable name is an author-authored key and is
              // matched byte-for-byte at import, so it is never prettified.
              <Chip key={name} size="sm" variant="warning" className="font-mono">
                {name}
              </Chip>
            ))}
          </div>
        );
      },
      meta: { width: 200 },
    },
    // Fields the listing already carries, exposed as columns and shipped
    // hidden — see `CATALOG_INITIAL_COLUMN_VISIBILITY`.
    //
    // None of them declares `meta.sortField`, and that is correct rather than an
    // omission: the server's sort axes are the closed `CatalogSort` union, so a
    // header offering to sort on any of these would request an axis the backend
    // does not accept and silently get the default order back. Making one
    // sortable is a backend change first.
    {
      id: 'resources',
      header: t('templates:CATALOG.COLUMNS.RESOURCES'),
      cell: ({ row }) => {
        // Package plane only — a resource IS one resource and carries no counts.
        // Null (not zero) when the server did not say; see `resourceTotal`.
        const total = resourceTotal(row.original);
        if (total === null) return <EmptyCell />;
        return (
          <span className={clsx('text-text-secondary tabular-nums', decorationClass(row.original))}>
            {total}
          </span>
        );
      },
      meta: { align: 'right', width: 96 },
    },
    {
      id: 'liveResources',
      header: t('templates:CATALOG.COLUMNS.LIVE_RESOURCES'),
      cell: ({ row }) => {
        const summary = row.original.importedEntry;
        if (!summary) return <EmptyCell />;
        return (
          <span className={clsx('text-text-secondary tabular-nums', decorationClass(row.original))}>
            {summary.liveResourceCount}
          </span>
        );
      },
      meta: { align: 'right', width: 112 },
    },
    {
      id: 'importedVersion',
      header: t('templates:CATALOG.COLUMNS.IMPORTED_VERSION'),
      // Paired with Version, this is the drift signal: "you are running 1.0.0, the
      // latest release is 1.2.0". Neither column answers that alone.
      cell: ({ row }) => {
        const imported = row.original.importedEntry?.lastVersion;
        if (!imported) return <EmptyCell />;
        return (
          <Chip
            size="sm"
            variant="soft"
            className={clsx('font-mono tabular-nums', decorationClass(row.original))}
          >
            {imported}
          </Chip>
        );
      },
      meta: { width: 128 },
    },
    {
      id: 'lastImported',
      header: t('templates:CATALOG.COLUMNS.LAST_IMPORTED'),
      cell: ({ row }) => {
        const lastImportedAt = row.original.importedEntry?.lastImportedAt;
        if (!lastImportedAt) return <EmptyCell />;
        return renderDateCell(lastImportedAt, clsx('text-sm', decorationClass(row.original)));
      },
      meta: { width: 124 },
    },
    {
      id: 'destinations',
      header: t('templates:CATALOG.COLUMNS.DESTINATIONS'),
      cell: ({ row }) => {
        const destinations = row.original.importedEntry?.destinations ?? [];
        if (destinations.length === 0) return <EmptyCell />;
        const shown = destinations.slice(0, TAG_CHIP_LIMIT);
        const overflow = destinations.length - shown.length;
        return (
          <div className={clsx('flex flex-wrap items-center gap-1', decorationClass(row.original))}>
            {shown.map((destination) => (
              <Chip key={destination} size="sm" variant="default">
                {destination}
              </Chip>
            ))}
            {overflow > 0 ? (
              <span className="text-text-secondary text-xs tabular-nums">{`+${overflow}`}</span>
            ) : null}
          </div>
        );
      },
      meta: { width: 160 },
    },
    {
      id: 'status',
      header: t('templates:CATALOG.COLUMNS.STATUS'),
      // Badges keep full opacity on a deprecated row: the badge is the thing
      // saying "deprecated", so dimming it would soften the only honest signal.
      cell: ({ row }) => <CatalogBadges entry={row.original} />,
      meta: { width: 184 },
    },
  ];
}
