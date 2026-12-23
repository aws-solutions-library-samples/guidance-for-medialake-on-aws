/**
 * `asset-table` — the linked-asset table.
 *
 * ## A plain semantic `<table>`, NOT `DataGrid`
 *
 * The identical call made for `relationship-table`, for the identical
 * reasons: `DataGrid` is ~4,800 lines whose state lives in the page's SEARCH PARAMS (so
 * several sections on one entity page would fight over the same keys), it offers
 * selection and edit affordances a read-only preview must not, and its server adapter
 * wants an infinite query this endpoint has no hook for. `DataGridEmpty`'s copy register
 * is mirrored by `AssetChrome`'s two empties instead, and the column-def helpers stay
 * unused because a four-column read-only table needs no column model.
 *
 * **There is no existing asset table anywhere in the repo** (`features/assets/` has no
 * components directory at all), so these are the first asset-table columns and there
 * were none to copy.
 *
 * ## Why the row's LINK is in the first cell
 *
 * An `<a>` cannot wrap a `<tr>` in valid HTML. So the name
 * cell holds the anchor — real `href`, real middle-click, real copy-link — and the rest
 * of the row is data beside it.
 *
 * ## Two placements land here, and the columns are CONDITIONAL
 *
 * `asset-table` is one of the two components `ComponentContract.offers_rows` admits, and it
 * is an asset component, so both `row` and `selection` slots are legal on it.
 *
 * Neither column is rendered when the server offered no slot for it — not a disabled
 * checkbox, not an empty `⋯` cell. The AC says "empty slots render nothing", and on a table
 * that has to mean the COLUMN, header included: a permanently empty trailing column is
 * chrome that says an action exists.
 *
 * The selection column is additionally cleared when the offered set goes away (a republish,
 * a workflow deletion), because a selection nothing can act on is a control with no purpose
 * — and leaving stale ids selected under a hidden toolbar is how a later "select all" acts on
 * rows the reader can no longer see.
 */

import { useI18n } from '@/i18n';
import { Checkbox, Chip } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import type { ContextSummaryActionSlot } from '../../api';
import { slotsForSection } from '../actionSlots';
import type { ViewComponentProps } from '../componentContract';
import { useSectionFlags } from '../SectionVisibilityContext';
import { SectionErrorState } from '../ViewSection';
import { useViewSurface } from '../ViewSurfaceContext';
import { WorkflowActionsMenu } from '../WorkflowActionsMenu';
import { assetRowTarget } from '../workflowLaunch';
import {
  AssetFooter,
  AssetLink,
  AssetPending,
  AssetSectionChrome,
  AssetSectionEmptyState,
} from './AssetChrome';
import { AssetGlyph } from './AssetTile';
import {
  assetStartSeconds,
  assetTitle,
  populatedAssetColumns,
  selectionLabel,
} from './assetSectionModel';
import { formatTimecode } from '@/shared/utils/format';
import { useAssetSection } from './useAssetSection';
import { useSectionSelection } from './useSectionSelection';

const CELL = 'px-2 py-1.5 align-middle';
const HEAD_CELL = `${CELL} text-micro-1 font-extrabold uppercase tracking-[0.08em] text-text-secondary`;

export function AssetTableSection({ section, entityId, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const state = useAssetSection({ section, entityId, summary });
  const { hideEmptyFields } = useSectionFlags(section);
  // Name and Type always have a value. Role, At and Linked are dropped when no loaded row fills them.
  const columns = populatedAssetColumns(state.rows, hideEmptyFields);
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const { launchWorkflow } = useViewSurface();

  // The server's effective sets for this section's two placements.
  const rowSlots = slotsForSection(summary, 'row', section.id);
  const selectionSlots = slotsForSection(summary, 'selection', section.id);

  // Shared with `asset-gallery` — see `useSectionSelection.ts` for the two invariants a
  // second copy of this would have drifted on.
  const selection = useSectionSelection(
    state.rows.map((row) => row.assetId),
    selectionSlots.length > 0
  );

  const launchRowAction = (slot: ContextSummaryActionSlot, row: (typeof state.rows)[number]) => {
    // Rule: row = entity + target ref. `entity` is still the PAGE entity — the target is the
    // row — and `buildLaunchInput` supplies both.
    launchWorkflow(slot, { placement: 'row', target: assetRowTarget(row) });
  };

  let body: React.ReactNode;
  if (state.isError) {
    body = <SectionErrorState onRetry={state.refetch} />;
  } else if (state.isEmpty) {
    body = <AssetSectionEmptyState sectionId={section.id} state={state} />;
  } else if (state.isPending) {
    body = <AssetPending section={section} />;
  } else {
    body = (
      <div className="overflow-x-auto">
        <table
          data-testid={`asset-table-${section.id}`}
          className="w-full border-collapse text-left text-[12.5px]"
        >
          <thead>
            <tr className="border-b border-[var(--surface-border)]">
              {selection.isEnabled ? (
                <th scope="col" className={HEAD_CELL}>
                  {/* The column exists to hold checkboxes; its own header is a name for
                      screen readers, not a visible word — a visible "Select" over a
                      checkbox column is noise every table in the repo omits. */}
                  <span className="sr-only">{t('VIEW_RENDERER.WORKFLOW.SELECT_COLUMN')}</span>
                </th>
              ) : null}
              <th scope="col" className={HEAD_CELL}>
                {t('VIEW_RENDERER.ASSET_COLUMN_NAME')}
              </th>
              <th scope="col" className={HEAD_CELL}>
                {t('VIEW_RENDERER.ASSET_COLUMN_TYPE')}
              </th>
              {columns.role ? (
                <th scope="col" className={HEAD_CELL}>
                  {t('VIEW_RENDERER.ASSET_COLUMN_ROLE')}
                </th>
              ) : null}
              {columns.at ? (
                <th scope="col" className={HEAD_CELL}>
                  {t('VIEW_RENDERER.ASSET_COLUMN_AT')}
                </th>
              ) : null}
              {columns.linked ? (
                <th scope="col" className={HEAD_CELL}>
                  {t('VIEW_RENDERER.ASSET_COLUMN_LINKED')}
                </th>
              ) : null}
              {rowSlots.length > 0 ? (
                <th scope="col" className={HEAD_CELL}>
                  <span className="sr-only">{t('VIEW_RENDERER.WORKFLOW.ROW_COLUMN')}</span>
                </th>
              ) : null}
            </tr>
          </thead>
          <tbody>
            {state.rows.map((row) => {
              const wireType = row.display?.assetType?.trim() ?? '';
              const linkedAt = row.createdAt ? formatDate(row.createdAt) : '';
              // WHERE the appearance is, versus WHEN the link was made — two different
              // facts, two columns. `linkedAt` is curation history; this is a position in
              // the programme, and it is what tells eleven rows of one asset apart.
              const startsAt = assetStartSeconds(row);
              return (
                <tr
                  key={row.relationshipId}
                  data-testid={`asset-table-row-${row.relationshipId}`}
                  className="border-b border-[var(--surface-border)] last:border-0 hover:bg-[var(--surface-bg-hover)]"
                >
                  {selection.isEnabled ? (
                    <td className={CELL}>
                      <Checkbox
                        isSelected={selection.isSelected(row.assetId)}
                        onChange={(next) => selection.toggle(row.assetId, next)}
                        data-testid={`asset-row-select-${row.relationshipId}`}
                        // The accessible name is the asset's title, not "select row N": a
                        // reader tabbing the column hears WHAT they are selecting.
                        aria-label={selectionLabel(row, untitled)}
                      />
                    </td>
                  ) : null}
                  <td className={CELL}>
                    <AssetLink
                      entityId={entityId}
                      row={row}
                      via="asset-row"
                      testId={`asset-row-${row.relationshipId}`}
                      className="block max-w-[28ch] truncate font-mono text-micro-1 font-semibold text-accent hover:underline"
                    >
                      {assetTitle(row, untitled)}
                    </AssetLink>
                  </td>
                  <td className={CELL} data-testid={`asset-row-type-${row.relationshipId}`}>
                    <span className="flex items-center gap-1.5">
                      <AssetGlyph assetType={wireType} className="size-3 shrink-0" />
                      <span className="text-micro-1 text-text-secondary">
                        {/* A never-resolved tombstone carries `asset_type: ""`, so the
                            humanizer has nothing to work with and the label says so
                            rather than rendering an empty cell. */}
                        {wireType === ''
                          ? t('VIEW_RENDERER.ASSET_TYPE_UNKNOWN')
                          : humanizeFieldName(wireType)}
                      </span>
                    </span>
                  </td>
                  {columns.role ? (
                    <td className={CELL} data-testid={`asset-row-role-${row.relationshipId}`}>
                      {row.relationshipType ? (
                        // Inert `Chip` (a `<span>`) — the `rtag` register, and the tallest
                        // thing in the row, which is what `ASSET_TABLE_ROW_HEIGHT` composes.
                        <Chip size="sm" variant="soft">
                          {humanizeFieldName(row.relationshipType)}
                        </Chip>
                      ) : (
                        <span aria-hidden="true" className="text-ev-micro-muted">
                          {'\u2014'}
                        </span>
                      )}
                    </td>
                  ) : null}
                  {columns.at ? (
                    <td className={CELL} data-testid={`asset-row-at-${row.relationshipId}`}>
                      {startsAt === null ? (
                        // The em dash is `aria-hidden` like the other empty cells: "—" read
                        // aloud is noise, and an empty cell already means "no value".
                        <span aria-hidden="true" className="text-ev-micro-muted">
                          {'\u2014'}
                        </span>
                      ) : (
                        <span className="whitespace-nowrap font-mono text-micro-1 text-text-secondary">
                          {formatTimecode(startsAt * 1000)}
                        </span>
                      )}
                    </td>
                  ) : null}
                  {columns.linked ? (
                    <td className={CELL} data-testid={`asset-row-linked-${row.relationshipId}`}>
                      {linkedAt === '' ? (
                        <span aria-hidden="true" className="text-ev-micro-muted">
                          {'\u2014'}
                        </span>
                      ) : (
                        <span className="whitespace-nowrap font-mono text-micro-1 text-ev-micro-muted">
                          {linkedAt}
                        </span>
                      )}
                    </td>
                  ) : null}
                  {rowSlots.length > 0 ? (
                    <td className={`${CELL} text-right`}>
                      <WorkflowActionsMenu
                        slots={rowSlots}
                        onLaunch={(slot) => launchRowAction(slot, row)}
                        trigger="overflow"
                        testId={`asset-row-actions-${row.relationshipId}`}
                      />
                    </td>
                  ) : null}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <AssetSectionChrome sectionId={section.id} summary={summary} state={state} />
      {/*
        The selection toolbar. Rendered only while the server offers a selection slot AND
        something is ticked — an empty selection has nothing to act on, and the contract
        refuses an empty `assetIds` array outright, so the toolbar must not be pressable
        before there is one.
      */}
      {selection.isEnabled && selection.selected.length > 0 ? (
        <div
          data-testid={`asset-selection-toolbar-${section.id}`}
          className="flex items-center gap-2 rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] px-2 py-1.5"
        >
          <span className="text-micro-1 font-semibold text-text-secondary">
            {t('VIEW_RENDERER.WORKFLOW.SELECTED_COUNT', { count: selection.selected.length })}
          </span>
          <WorkflowActionsMenu
            slots={selectionSlots}
            onLaunch={(slot) =>
              // Rule: selection = entity + asset ids.
              launchWorkflow(slot, { placement: 'selection', assetIds: selection.selected })
            }
            testId={`asset-selection-run-workflow-${section.id}`}
          />
        </div>
      ) : null}
      {body}
      <AssetFooter
        sectionId={section.id}
        footer={state.footer}
        expanded={state.expanded}
        onExpand={state.expand}
      />
    </div>
  );
}
