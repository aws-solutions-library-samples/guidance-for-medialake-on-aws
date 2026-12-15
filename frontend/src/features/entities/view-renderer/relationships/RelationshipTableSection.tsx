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
 * the column-def helpers stay unused because a five-column read-only table does not
 * need a column model.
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

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import { AnalysisStatusBadge } from '../../components/AnalysisStatusBadge';
import { readAnalysisStatus } from '../../model/analysisStatus';
import { useRelationshipTypes } from '../../api';
import type { ViewComponentProps } from '../componentContract';
import { sectionPrimaryCount } from '../groupCounts';
import { useEntityIdentityResolver } from '../identity';
import { useSectionLink } from '../linking/LinkBusContext';
import { sectionLinkKey } from '../linking/linkBus';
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
  counterpartTitle,
  counterpartTypeLabels,
  edgeColumns,
  edgeValueOf,
  relationshipPreviewSize,
} from './relationshipSectionModel';
import { useRelationshipSection } from './useRelationshipSection';
import { InterviewRangeLink } from './InterviewRangeLink';
import { UnlinkButton } from './UnlinkRelationship';
import type { ContextSummaryActionSlot } from '../../api';
import { slotsForSection } from '../actionSlots';
import { useViewSurface } from '../ViewSurfaceContext';
import { WorkflowActionsMenu } from '../WorkflowActionsMenu';
import { relationshipRowTarget } from '../workflowLaunch';

const CELL = 'px-2 py-1.5 align-middle';
const HEAD_CELL = `${CELL} text-micro-1 font-extrabold uppercase tracking-[0.08em] text-text-secondary`;

export function RelationshipTableSection({
  section,
  entityId,
  entity,
  summary,
}: ViewComponentProps) {
  const { t } = useI18n('entities');
  const previewSize = relationshipPreviewSize(section, 'table');
  const state = useRelationshipSection({ section, entityId, entity, summary, previewSize });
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
        relationshipType={state.profile.relationshipType}
      />
    );
  }

  // Held until the direction is a decision, so the table cannot draw the wrong
  // half — and, more importantly, cannot draw the designed empty state for it.
  if (!state.isDirectionDecided) return <RelationshipPending section={section} />;

  const label = section.label || t('VIEW_RENDERER.UNTITLED_SECTION');
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const columns = edgeColumns(state.profile, humanizeFieldName);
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
      <div className="overflow-x-auto">
        <table
          data-testid={`relationship-table-${section.id}`}
          className="w-full border-collapse text-left text-[12.5px]"
        >
          <thead>
            <tr className="border-b border-[var(--surface-border)]">
              <th scope="col" className={HEAD_CELL}>
                {t('VIEW_RENDERER.RELATIONSHIP_COLUMN_NAME')}
              </th>
              {columns.map((column) => (
                <th
                  key={column.field}
                  scope="col"
                  data-testid={`relationship-column-${column.field}`}
                  className={HEAD_CELL}
                >
                  {/* The humanized authored key. There is no edge-field LABEL
                      contract anywhere reachable, so this is the honest header —
                      recorded as a residual against the Schema Service. */}
                  {column.label}
                </th>
              ))}
              <th scope="col" className={HEAD_CELL}>
                {t('VIEW_RENDERER.RELATIONSHIP_COLUMN_PROVENANCE')}
              </th>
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
          <tbody>
            {state.rows.map((row) => (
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
                  link.hover === row.counterpart.entityId && 'bg-[var(--surface-bg-hover)]'
                )}
              >
                <td className={CELL}>
                  <CounterpartLink
                    entityId={entityId}
                    row={row}
                    via="relationship-row"
                    testId={`relationship-row-${row.relationshipId}`}
                    className="block max-w-[22ch] truncate font-semibold text-accent hover:underline"
                  >
                    {/* The cell truncates at 22ch; the full title stays readable on hover. */}
                    <span title={counterpartTitle(row, untitled)}>
                      {counterpartTitle(row, untitled)}
                    </span>
                  </CounterpartLink>
                  <AnalysisStatusBadge
                    info={readAnalysisStatus(row.counterpart)}
                    className="mt-0.5"
                    data-testid={`relationship-table-analysis-status-${row.relationshipId}`}
                  />
                  <InterviewRangeLink row={row} className="-ml-1 mt-0.5 inline-block" />
                </td>
                {columns.map((column) => (
                  <td
                    key={column.field}
                    data-testid={`relationship-cell-${row.relationshipId}-${column.field}`}
                    className={CELL}
                  >
                    <EdgeValue cell={edgeValueOf(row, column.field)} />
                  </td>
                ))}
                <td className={CELL} data-testid={`relationship-provenance-${row.relationshipId}`}>
                  <RelationshipProvenance row={row} />
                </td>
                {rowSlots.length > 0 ? (
                  <td className={`${CELL} text-right`}>
                    <WorkflowActionsMenu
                      slots={rowSlots}
                      onLaunch={(slot) => launchRowAction(slot, row)}
                      trigger="overflow"
                      testId={`relationship-row-actions-${row.relationshipId}`}
                    />
                  </td>
                ) : null}
                {unlinkable ? (
                  <td className={`${CELL} text-right`}>
                    <UnlinkButton
                      entityId={entityId}
                      relationshipId={row.relationshipId}
                      name={counterpartTitle(row, untitled)}
                    />
                  </td>
                ) : null}
              </tr>
            ))}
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
