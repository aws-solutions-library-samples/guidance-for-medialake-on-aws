/**
 * `relationship-table` — the edge-metadata table (the Episode cast table, the
 * Person appearances table).
 *
 * ## A plain semantic `<table>`, NOT `DataGrid`
 *
 * `DataGrid` is ~4,800 lines of URL-synced grid state, selection, bulk actions, an
 * edit dialog and an infinite-query adapter. Three reasons it is the wrong tool
 * here, each independently sufficient:
 *
 * 1. its state lives in the page's SEARCH PARAMS, so several relationship sections
 *    on one entity page would fight over the same keys;
 * 2. it offers selection and edit affordances a read-only preview must not, and
 *    "row click fires an action" (its `RowAction` shape) is banned for these rows;
 * 3. its server adapter wants an infinite query, and this endpoint has no infinite
 *    hook.
 *
 * `DataGridEmpty`'s copy register is mirrored by `RelationshipEmpty` instead, and
 * the column-def helpers stay unused: the columns here are the pure model in
 * `tableColumns.ts`, read off the definition.
 *
 * ## The columns are AUTHORED
 *
 * After the name the table draws `relationshipProfile.tableColumns`, in order: the linked
 * entity's type, its fields (asked for on the read as `targetFields`), the link's fields,
 * a length, and who linked it. With none authored it draws one column per `edgeFields`
 * entry. Nothing is added that the author did not list, and a column that says nothing on
 * the loaded rows is left out while `hideEmptyFields` is on (see `tableColumns.ts`).
 *
 * ## Why the row's LINK is in the first cell
 *
 * An `<a>` cannot wrap a `<tr>` in valid HTML. So the counterpart title cell holds
 * the anchor — real `href`, real middle-click, real copy-link — and the rest of the
 * row is data beside it. The list and card renderers wrap the whole row/card
 * because there the anchor legally can.
 *
 * ## Linking
 *
 * The table PUBLISHES its hovered/focused row's counterpart on the section's
 * `(relationshipType, direction)` link key, so a linked map raises that pin, and shades a
 * row hovered elsewhere. `linking: false` takes it off the bus.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { formatDuration, formatTimecode } from '@/shared/utils/format';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import { AnalysisStatusBadge } from '../../components/AnalysisStatusBadge';
import { readAnalysisStatus } from '../../model/analysisStatus';
import { useRelationshipTypes } from '../../api';
import type { ViewComponentProps } from '../componentContract';
import { sectionPrimaryCount } from '../groupCounts';
import { displayHeaderValue } from '../headerBindings';
import { useEntityIdentityResolver } from '../identity';
import { useSectionLink } from '../linking/LinkBusContext';
import { sectionLinkKey } from '../linking/linkBus';
import { useSectionFlags } from '../SectionVisibilityContext';
import { SectionErrorState } from '../ViewSection';
import {
  CounterpartLink,
  EdgeValue,
  RelationshipCount,
  RelationshipEmpty,
  RelationshipFooter,
  RelationshipPending,
  RelationshipProvenance,
  RelationshipUnbound,
  RelationshipUnpublished,
} from './RelationshipChrome';
import {
  canUnlinkRows,
  counterpartInterviewLink,
  counterpartTitle,
  counterpartTypeLabels,
  relationshipPreviewSize,
  relationshipProfileOf,
  type EdgeCell,
} from './relationshipSectionModel';
import {
  columnDrawsTags,
  populatedTableColumns,
  tableCellOf,
  tableColumnsOf,
  targetFieldsOf,
  type TableCell,
  type TableColumn,
} from './tableColumns';
import { useRelationshipSection } from './useRelationshipSection';
import { InterviewRangeLink } from './InterviewRangeLink';
import { UnlinkButton } from './UnlinkRelationship';
import type { ContextSummaryActionSlot, RelationshipSectionRow } from '../../api';
import { slotsForSection } from '../actionSlots';
import { useViewSurface } from '../ViewSurfaceContext';
import { WorkflowActionsMenu } from '../WorkflowActionsMenu';
import { relationshipRowTarget } from '../workflowLaunch';

const CELL = 'px-2 py-1.5 align-middle';
const HEAD_CELL = `${CELL} text-micro-1 font-extrabold uppercase tracking-[0.08em] text-text-secondary`;
const MONO = 'whitespace-nowrap font-mono text-micro-1 text-text-secondary';

/*
  The NARROW layout: under 30rem of its OWN width (a phone, a rail, a three-column zone) the
  table stops being a grid and each row becomes a short block: the name on its own line,
  then each value that has something to say, with its column header in front of it.

  It used to keep its columns and scroll sideways. On a phone that showed the name and one
  column, with nothing to say three more were off the edge.

  Measured against the table's wrapper (`@container/reltable`), not the window: the same
  table is wide in a page-width zone and narrow in a rail on the same screen. One DOM for
  both, so there is one set of cells, links and test handles. The classes are spelled out
  whole because Tailwind finds them by reading this file as text.
*/
const NARROW_TABLE = '@max-[30rem]/reltable:block';
const NARROW_HEAD = '@max-[30rem]/reltable:sr-only';
const NARROW_ROW =
  '@max-[30rem]/reltable:flex @max-[30rem]/reltable:flex-wrap @max-[30rem]/reltable:items-baseline @max-[30rem]/reltable:gap-x-3 @max-[30rem]/reltable:gap-y-1 @max-[30rem]/reltable:px-1 @max-[30rem]/reltable:py-2';
const NARROW_NAME_CELL =
  '@max-[30rem]/reltable:block @max-[30rem]/reltable:basis-full @max-[30rem]/reltable:p-0';
/** A value cell: inline, its header in front. One with nothing to say is left out. */
const NARROW_VALUE_CELL =
  '@max-[30rem]/reltable:inline-flex @max-[30rem]/reltable:items-baseline @max-[30rem]/reltable:gap-1 @max-[30rem]/reltable:p-0 @max-[30rem]/reltable:data-[absent=true]:hidden @max-[30rem]/reltable:before:content-[attr(data-label)] @max-[30rem]/reltable:before:text-micro-2 @max-[30rem]/reltable:before:font-extrabold @max-[30rem]/reltable:before:uppercase @max-[30rem]/reltable:before:tracking-[0.08em] @max-[30rem]/reltable:before:text-ev-micro-muted';
const NARROW_ACTION_CELL = '@max-[30rem]/reltable:ml-auto @max-[30rem]/reltable:p-0';

/** The header's and the cells' test handle: the first field, or the source's own name. */
function columnHandle(column: TableColumn): string {
  return column.source === 'edge' || column.source === 'target'
    ? (column.fields[0] ?? column.source)
    : column.source;
}

/**
 * A position in the linked entity's programme.
 *
 * On an interview, a position from its start up to its end is a link that opens the
 * programme hour there (the interview's own range marked when the position is its start),
 * which is what the "02:42–05:51" link under the name did before the table had time
 * columns. Its end, and a time on anything else, is text: there is nothing to play.
 */
function TimecodeValue({ row, seconds }: { row: RelationshipSectionRow; seconds: number }) {
  const { t } = useI18n('entities');
  const text = formatTimecode(seconds * 1000);
  const link = counterpartInterviewLink(row);
  // Playable from the interview's start up to, not at, its end: a play mark on the END
  // would open the programme at the moment the interview is over.
  const playable =
    link !== null &&
    seconds >= link.startSeconds - 0.5 &&
    (link.endSeconds === null || seconds < link.endSeconds - 0.5);
  if (!link || !playable) return <span className={MONO}>{text}</span>;
  return (
    <Link
      to="/assets/$assetId"
      params={{ assetId: link.assetId }}
      search={Math.abs(seconds - link.startSeconds) < 0.5 ? link.search : { t: seconds }}
      aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: text })}
      // The same words on hover: a bare "40:48" does not say what it is measured from.
      title={t('INTERVIEW_TIMING.OPEN_AT', { time: text })}
      className={clsx(
        // Accent and a play mark, like the name beside it: as muted grey text it read as
        // a number, and nothing showed it plays the programme from there.
        'inline-flex items-center gap-1 whitespace-nowrap rounded font-mono text-micro-1 text-accent',
        'hover:underline',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
      )}
    >
      <Play aria-hidden="true" className="h-2.5 w-2.5 shrink-0 fill-current" />
      {text}
    </Link>
  );
}

/** One table cell, by the kind its value classified as. */
function TableCellValue({
  row,
  cell,
  drawsTags,
  typeLabel,
}: {
  row: RelationshipSectionRow;
  cell: TableCell;
  /** Whether this column's short values are pills (see `columnDrawsTags`). */
  drawsTags: boolean;
  typeLabel: (slug: string) => string;
}) {
  switch (cell.kind) {
    case 'linked':
      return <RelationshipProvenance row={row} />;
    case 'type':
      return <span className="text-micro-1 text-text-secondary">{typeLabel(cell.parts[0])}</span>;
    case 'timecode':
      return <TimecodeValue row={row} seconds={cell.seconds ?? 0} />;
    case 'duration':
      return <span className={MONO}>{formatDuration(cell.seconds)}</span>;
    case 'date': {
      // An instant (a story's start, an event's) reads as the reader's local date AND
      // time, the way the page header shows it. As a date alone a story that starts and
      // ends the same evening showed the same day in both columns. A calendar day, and a
      // day widened to midnight UTC, stay a date (`displayHeaderValue`, `edgeDateText`).
      const instant = displayHeaderValue(cell.parts[0]);
      return instant === cell.parts[0] ? (
        <EdgeValue cell={cell as EdgeCell} />
      ) : (
        <span className={MONO}>{instant}</span>
      );
    }
    case 'tag':
      return (
        <EdgeValue cell={{ kind: drawsTags ? 'tag' : 'text', parts: cell.parts } as EdgeCell} />
      );
    default:
      return <EdgeValue cell={cell as EdgeCell} />;
  }
}

export function RelationshipTableSection({
  section,
  entityId,
  entity,
  summary,
}: ViewComponentProps) {
  const { t } = useI18n('entities');
  const previewSize = relationshipPreviewSize(section, 'table');
  // The authored columns, before the read: the fields of each linked entity they name are
  // part of what the read asks for.
  const authoredColumns = tableColumnsOf(relationshipProfileOf(section), humanizeFieldName);
  const state = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    reportEmpty: true,
    targetFields: targetFieldsOf(authoredColumns),
  });
  const { hideEmptyFields } = useSectionFlags(section);
  // On the link bus as a PUBLISHER: hovering or focusing a row raises the
  // counterpart's pin on a linked map. `null` key = linking off, nothing published.
  const link = useSectionLink(
    sectionLinkKey(
      section,
      state.profile?.relationshipType,
      state.direction,
      state.isDirectionDecided
    )
  );
  const { data: relationshipTypes } = useRelationshipTypes();
  const resolveIdentity = useEntityIdentityResolver();
  const { launchWorkflow } = useViewSurface();

  /*
    `relationship-table` is the other component `ComponentContract.offers_rows`
    admits. It is NOT an asset component, so `selection` slots are refused on it at publish
    (ENTITYVIEW-017) and there is deliberately no selection column here.

    The trailing `⋯` column is not rendered at all when the server offered no row slot — the
    AC's "empty slots render nothing", which on a table means the column and its header.
    Declared before the three early returns below so the hook order is stable; a `useMemo`
    would not be, and this is a filter over an array that is already memoised upstream.
  */
  const rowSlots = slotsForSection(summary, 'row', section.id);
  const launchRowAction = (slot: ContextSummaryActionSlot, row: (typeof state.rows)[number]) => {
    // Rule: row = entity + target ref. `kind: 'entity'` — a relationship row names a
    // counterpart ENTITY, and the edge rides along because the same counterpart may be
    // linked twice under different relationship types.
    launchWorkflow(slot, { placement: 'row', target: relationshipRowTarget(row) });
  };

  if (state.profile === null) return <RelationshipUnbound sectionId={section.id} />;
  if (state.isUnpublished) {
    return (
      <RelationshipUnpublished
        sectionId={section.id}
        relationshipType={state.profile?.relationshipType ?? ''}
      />
    );
  }

  // Held until the direction is a decision, so the table cannot draw the wrong
  // half — and, more importantly, cannot draw the designed empty state for it.
  if (!state.isDirectionDecided) return <RelationshipPending section={section} />;

  const label = section.label || t('VIEW_RENDERER.UNTITLED_SECTION');
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const columns = populatedTableColumns(authoredColumns, state.rows, hideEmptyFields);
  const tagColumns = new Set(
    columns.filter((column) => columnDrawsTags(column, state.rows)).map((column) => column.key)
  );
  const headerOf = (column: TableColumn): string => {
    if (column.label) return column.label;
    switch (column.source) {
      case 'type':
        return t('VIEW_RENDERER.RELATIONSHIP_COLUMN_TYPE');
      case 'length':
        return t('VIEW_RENDERER.RELATIONSHIP_COLUMN_LENGTH');
      case 'linked':
        return t('VIEW_RENDERER.RELATIONSHIP_COLUMN_PROVENANCE');
      default:
        // The humanized field key. There is no field LABEL on the row, so this is the
        // honest header; an author who wants another one sets `label`.
        return humanizeFieldName(column.fields[0] ?? '');
    }
  };
  const typeLabel = (slug: string) => resolveIdentity(slug).label;
  const unlinkable = canUnlinkRows(summary, state.direction, Boolean(state.profile.via));

  const count = (
    <RelationshipCount
      sectionId={section.id}
      count={sectionPrimaryCount(section, summary, relationshipTypes)}
    />
  );

  if (state.isError) {
    return (
      <div className="space-y-2">
        {count}
        <SectionErrorState onRetry={state.refetch} />
      </div>
    );
  }

  // The read is in flight and there is no row to judge a column by. A header row drawn
  // now would list every authored column and then drop the empty ones when the rows
  // land, so the table waits. The count is the summary's and is already an answer.
  if (state.isPending && state.rows.length === 0) {
    return (
      <div className="space-y-2">
        {count}
        <RelationshipPending section={section} />
      </div>
    );
  }

  if (state.isEmpty) {
    return (
      <div className="space-y-2">
        {count}
        <RelationshipEmpty
          sectionId={section.id}
          label={label}
          // Two conditions, both necessary. The server's capability, fail-closed —
          // and the direction, because `LinkRelationshipDialog` makes the page
          // entity the SOURCE and filters types to `sourceTypes.includes(pageType)`,
          // which is the exact negation of the condition that derived `incoming`.
          // On an incoming section the dialog's picker cannot offer this section's
          // own relationship type, so the button could not complete its task.
          // A two-hop section cannot be linked into: its rows are the SECOND hop's links.
          canLink={
            summary?.actions?.link === true && state.direction === 'outgoing' && !state.profile.via
          }
          counterpartTypes={counterpartTypeLabels(
            state.profile.relationshipType,
            state.direction,
            relationshipTypes,
            (slug) => resolveIdentity(slug).label,
            {
              pageTypeId: entity?.entityTypeId || summary?.entityType || null,
              declared: state.profile.counterpartTypes,
            }
          )}
        />
      </div>
    );
  }

  return (
    <div className="space-y-2">
      {count}
      <div className="@container/reltable overflow-x-auto">
        <table
          data-testid={`relationship-table-${section.id}`}
          className={clsx('w-full border-collapse text-left text-[12.5px]', NARROW_TABLE)}
        >
          <thead className={NARROW_HEAD}>
            <tr className="border-b border-[var(--surface-border)]">
              <th scope="col" className={HEAD_CELL}>
                {t('VIEW_RENDERER.RELATIONSHIP_COLUMN_NAME')}
              </th>
              {columns.map((column) => (
                <th
                  key={column.key}
                  scope="col"
                  data-testid={`relationship-column-${columnHandle(column)}`}
                  data-column-source={column.source}
                  className={HEAD_CELL}
                >
                  {headerOf(column)}
                </th>
              ))}
              {rowSlots.length > 0 ? (
                <th scope="col" className={HEAD_CELL}>
                  <span className="sr-only">{t('VIEW_RENDERER.WORKFLOW.ROW_COLUMN')}</span>
                </th>
              ) : null}
              {unlinkable ? (
                <th scope="col" className={HEAD_CELL}>
                  <span className="sr-only">{t('RELATIONSHIPS.REMOVE')}</span>
                </th>
              ) : null}
            </tr>
          </thead>
          <tbody className={NARROW_TABLE}>
            {state.rows.map((row) => {
              const cells = columns.map((column) => ({ column, cell: tableCellOf(row, column) }));
              // A time column already carries the link that opens the programme there, so
              // the range under the name would say it twice.
              const hasTimeCell = cells.some(
                ({ column, cell }) => column.source === 'target' && cell.kind === 'timecode'
              );
              return (
                <tr
                  key={row.relationshipId}
                  data-testid={`relationship-table-row-${row.relationshipId}`}
                  data-highlighted={link.hover === row.counterpart.entityId ? 'true' : 'false'}
                  onMouseEnter={() => link.publishHover(row.counterpart.entityId)}
                  onMouseLeave={() => link.publishHover(null)}
                  onFocus={() => link.publishHover(row.counterpart.entityId)}
                  onBlur={() => link.publishHover(null)}
                  className={clsx(
                    'group/row border-b border-[var(--surface-border)] last:border-0 hover:bg-[var(--surface-bg-hover)]',
                    NARROW_ROW,
                    link.hover === row.counterpart.entityId && 'bg-[var(--surface-bg-hover)]'
                  )}
                >
                  <td className={clsx(CELL, NARROW_NAME_CELL)}>
                    <CounterpartLink
                      entityId={entityId}
                      row={row}
                      via="relationship-row"
                      testId={`relationship-row-${row.relationshipId}`}
                      className="block min-w-[16ch] max-w-[48ch] font-semibold text-accent hover:underline"
                    >
                      {/* The whole title, on up to two lines: the name is what the row is
                        for, and it used to be cut at 22 characters beside empty space. */}
                      <span className="line-clamp-2" title={counterpartTitle(row, untitled)}>
                        {counterpartTitle(row, untitled)}
                      </span>
                    </CounterpartLink>
                    <AnalysisStatusBadge
                      info={readAnalysisStatus(row.counterpart)}
                      className="mt-0.5"
                      data-testid={`relationship-table-analysis-status-${row.relationshipId}`}
                    />
                    {hasTimeCell ? null : (
                      <InterviewRangeLink row={row} className="-ml-1 mt-0.5 inline-block" />
                    )}
                  </td>
                  {cells.map(({ column, cell }) => (
                    <td
                      key={column.key}
                      data-testid={
                        column.source === 'linked'
                          ? `relationship-provenance-${row.relationshipId}`
                          : `relationship-cell-${row.relationshipId}-${columnHandle(column)}`
                      }
                      // Read by the narrow layout: the header to put in front of the
                      // value, and whether there is a value to show at all.
                      data-label={headerOf(column)}
                      data-absent={cell.kind === 'absent' ? 'true' : 'false'}
                      className={clsx(CELL, NARROW_VALUE_CELL)}
                    >
                      <TableCellValue
                        row={row}
                        cell={cell}
                        drawsTags={tagColumns.has(column.key)}
                        typeLabel={typeLabel}
                      />
                    </td>
                  ))}
                  {rowSlots.length > 0 ? (
                    <td className={clsx(CELL, 'text-right', NARROW_ACTION_CELL)}>
                      <WorkflowActionsMenu
                        slots={rowSlots}
                        onLaunch={(slot) => launchRowAction(slot, row)}
                        trigger="overflow"
                        testId={`relationship-row-actions-${row.relationshipId}`}
                      />
                    </td>
                  ) : null}
                  {unlinkable ? (
                    <td className={clsx(CELL, 'text-right', NARROW_ACTION_CELL)}>
                      <UnlinkButton
                        entityId={entityId}
                        relationshipType={state.profile?.relationshipType ?? ''}
                        direction={state.direction ?? ''}
                        relationshipId={row.relationshipId}
                        name={counterpartTitle(row, untitled)}
                      />
                    </td>
                  ) : null}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <RelationshipFooter
        sectionId={section.id}
        footer={state.footer}
        expanded={state.expanded}
        onExpand={state.expand}
      />
    </div>
  );
}
