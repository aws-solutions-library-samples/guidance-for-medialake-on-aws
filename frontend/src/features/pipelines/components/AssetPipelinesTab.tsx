/**
 * AssetPipelinesTab — the asset detail "Pipelines" tab.
 *
 * "Where is this asset now, and what's been done to it?" A live Now Processing
 * card (running executions touching this asset) above a newest-first History of
 * runs that processed or produced it. Replaces the former Technical tab. Rows
 * open the execution detail drawer in the viewer's lens (handled by the parent).
 */

import { useMemo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  ALL_CHIP_ID,
  PanelSectionToolbar,
  useDisclosureCommander,
  useDisclosureCommand,
  type DisclosureCommand,
} from '@/shared/components/panel';
import { surfaceClasses } from '@/config/surface';
import { formatDateTime } from '@/shared/utils/format';
import { StatusPill } from './StatusPill';
import { ProducedAssetList } from './ProducedAssetChip';
import { producedForAsset } from './producedAssetModel';
import { nowProcessing, history, isEmpty, newestExecutionId } from './assetHistoryModel';
import { AssetStoriesSummary } from './AssetStoriesSummary';
import type { Execution, ProducedAssetRef } from '../types';

/** Deck-standard micro pill (matches the Files rail's pill vocabulary). */
const metaPillClass =
  'inline-flex items-center rounded-full border border-border bg-surface px-1.5 py-px ' +
  'font-mono text-[9px] font-bold text-text-secondary whitespace-nowrap';

export interface AssetPipelinesTabProps {
  executions: Execution[];
  onOpenExecution?: (executionId: string) => void;
  /** The asset this lens is scoped to — filters produced refs to it. */
  assetId?: string;
  /**
   * Per-produced-artifact slot, rendered as the last row of its chip.
   *
   * Exists so the host can attach facts this feature does not fetch. The
   * asset-detail lens puts each representation's provenance (produced-at, its
   * lineage) here, replacing a separate stack of provenance cards that repeated
   * this run's own pipeline name once per representation.
   */
  renderProducedDetail?: (producedRef: ProducedAssetRef) => ReactNode;
}

/**
 * "run → Viewing Proxy v4" cross-links under a run row.
 *
 * The refs now carry their own purposes, so there is no `repNameById` map to
 * inject and no `onOpenProduced` callback to plumb: the chip labels itself and
 * navigates by URL. That also makes the link shareable, which a callback that
 * only switched a local tab never was.
 */
function ProducedChips({
  execution,
  assetId,
  renderProducedDetail,
}: {
  execution: Execution;
  assetId?: string;
  renderProducedDetail?: (producedRef: ProducedAssetRef) => ReactNode;
}) {
  const refs = producedForAsset(execution.producedAssets, assetId);
  if (refs.length === 0) return null;
  return (
    <div className="flex flex-col gap-1" data-testid="produced-chips">
      <ProducedAssetList
        producedAssets={refs}
        executionId={execution.executionId}
        // This lens is already scoped to one asset, so repeating its id on every
        // chip would be noise.
        hideAssetLink
        // Files open with the artifact. In the drawer a collapsed component list
        // keeps a long run scannable, but here the artifact rows are already
        // behind the run's own disclosure — asking for a second click to reach the
        // files makes the reader open two things to learn what a run produced.
        defaultExpanded
        renderDetail={renderProducedDetail}
      />
    </div>
  );
}

/**
 * One run, one card. Layout per the asset-detail review:
 * - top row: the pipeline name owns the full width (truncating with a little
 *   breathing room), the as-ran version pill sits top-right;
 * - bottom row: started date bottom-left, status chip bottom-right;
 * - the short run number is gone — it identified nothing a user could act on;
 * - produced artifacts render INSIDE the card, so they read as part of this
 *   run's history rather than as extra floating pipeline entries.
 */
function RunCard({
  execution,
  live,
  assetId,
  onOpenExecution,
  renderProducedDetail,
  disclosure,
  defaultOpen,
}: {
  execution: Execution;
  live: boolean;
  assetId?: string;
  onOpenExecution?: (executionId: string) => void;
  renderProducedDetail?: (producedRef: ProducedAssetRef) => ReactNode;
  /** Section-wide collapse/expand command from the toolbar chevrons. */
  disclosure?: DisclosureCommand | null;
  /** Whether this card's produced list starts open (the newest run's does). */
  defaultOpen?: boolean;
}) {
  const { t } = useI18n('workflows');
  const body = (
    <>
      {/* Top row: full-width name, version pill right-aligned. */}
      <span className="flex min-w-0 items-center gap-2">
        <span className="min-w-0 flex-1 truncate pr-1 text-xs font-semibold text-text">
          {execution.pipelineName}
        </span>
        {execution.pipelineVersion != null && (
          <span
            className={clsx(metaPillClass, 'shrink-0')}
            title={t('PIPELINES.EXECUTIONS.ASSET.VERSION_TITLE', {
              version: execution.pipelineVersion,
            })}
          >
            {t('PIPELINES.EXECUTIONS.ASSET.VERSION_PILL', {
              version: execution.pipelineVersion,
            })}
          </span>
        )}
      </span>
      {/* Bottom row: started date left, status chip + coverage badge right. */}
      <span className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span className="whitespace-nowrap text-[10px] text-text-tertiary">
          {execution.startTime
            ? t('PIPELINES.EXECUTIONS.ASSET.STARTED', {
                date: formatDateTime(execution.startTime),
              })
            : t('PIPELINES.EXECUTIONS.ASSET.NOT_STARTED')}
        </span>
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          <StatusPill status={execution.status} />
        </span>
      </span>
    </>
  );
  return (
    <div
      className={clsx(
        surfaceClasses('raised', { hover: true, rounded: 'md' }),
        // Left accent marks the live/active run.
        live && 'border-l-2 border-l-primary',
        'overflow-hidden'
      )}
      data-testid="run-card"
    >
      {/* Only a real handler earns a focusable button — without one, a
          tabbable control that does nothing teaches keyboard users to
          distrust the card. */}
      {onOpenExecution ? (
        <button
          type="button"
          onClick={() => onOpenExecution(execution.executionId)}
          className={clsx(
            'block w-full p-2.5 text-left',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        >
          {body}
        </button>
      ) : (
        <div className="p-2.5">{body}</div>
      )}
      <ProducedChipsInCard
        execution={execution}
        assetId={assetId}
        renderProducedDetail={renderProducedDetail}
        disclosure={disclosure}
        defaultOpen={defaultOpen}
      />
    </div>
  );
}

/**
 * The run's produced artifacts, behind their own disclosure.
 *
 * The toggle is a SIBLING of the card's main button, never nested inside it: the
 * card body opens the execution drawer, and an interactive control inside
 * another interactive control is both an accessibility trap and ambiguous for
 * pointer users. So the header row stays "open this run" and the strip below it
 * is "show what it made".
 *
 * Only the newest run starts open. An asset that has been through several
 * pipelines otherwise opens the tab as a wall of artifact rows, which buries the
 * run history the tab exists to show; the toolbar chevrons expand the rest in one
 * press.
 */
function ProducedChipsInCard({
  execution,
  assetId,
  renderProducedDetail,
  disclosure,
  defaultOpen = false,
}: {
  execution: Execution;
  assetId?: string;
  renderProducedDetail?: (producedRef: ProducedAssetRef) => ReactNode;
  disclosure?: DisclosureCommand | null;
  defaultOpen?: boolean;
}) {
  const { t } = useI18n('workflows');
  const refs = producedForAsset(execution.producedAssets, assetId);
  // Hooks run unconditionally — the early return comes after.
  const { isOpen, toggle } = useDisclosureCommand(disclosure, defaultOpen);
  if (refs.length === 0) return null;

  return (
    <div className="px-2.5 pb-2.5">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={isOpen}
        className={clsx(
          'flex w-full items-center gap-1 rounded-md py-0.5',
          'text-[10px] font-semibold text-text-secondary',
          'hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
        data-testid="produced-disclosure-toggle"
      >
        <ChevronRight
          aria-hidden="true"
          size={12}
          className={clsx('shrink-0 transition-transform duration-150', isOpen && 'rotate-90')}
        />
        {t('PIPELINES.EXECUTIONS.ASSET.PRODUCED_DISCLOSURE', { count: refs.length })}
      </button>
      {isOpen && (
        <div className="mt-1">
          <ProducedChips
            execution={execution}
            assetId={assetId}
            renderProducedDetail={renderProducedDetail}
          />
        </div>
      )}
    </div>
  );
}

export function AssetPipelinesTab({
  executions,
  onOpenExecution,
  assetId,
  renderProducedDetail,
}: AssetPipelinesTabProps) {
  const { t } = useI18n('workflows');
  const [query, setQuery] = useState('');
  const [section, setSection] = useState<string>(ALL_CHIP_ID);
  // Collapse/expand every run's artifact list from the toolbar. A one-shot
  // command, not a persisted boolean — see useDisclosureCommand for why a
  // `forcedOpen` prop leaves the per-card toggles dead after the first press.
  const { command, collapseAll, expandAll } = useDisclosureCommander();

  const allLive = nowProcessing(executions);
  const allPast = history(executions);
  // Computed over ALL runs, not the filtered view, so which card is open does not
  // change as the reader types in the filter.
  const newestId = newestExecutionId(executions);

  // Narrowed by both controls in one pass, so the empty state below reflects
  // what is actually on screen.
  const { live, past } = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = (execution: Execution) =>
      !needle || (execution.pipelineName ?? '').toLowerCase().includes(needle);
    return {
      live: section === 'history' ? [] : allLive.filter(matches),
      past: section === 'now' ? [] : allPast.filter(matches),
    };
  }, [allLive, allPast, query, section]);

  if (isEmpty(executions)) {
    return (
      <p className="p-4 text-sm text-text-secondary" data-testid="asset-pipelines-empty">
        {t('PIPELINES.EXECUTIONS.ASSET.EMPTY')}
      </p>
    );
  }

  return (
    <div className="space-y-4 p-3" data-testid="asset-pipelines-tab">
      <PanelSectionToolbar
        query={query}
        onQueryChange={setQuery}
        filterPlaceholder={t('PIPELINES.EXECUTIONS.ASSET.FILTER_PLACEHOLDER')}
        // The chevrons drive each run's artifact list, which is the only thing on
        // this tab that collapses. They were omitted while the cards were flat.
        onCollapseAll={collapseAll}
        onExpandAll={expandAll}
        chips={[
          { id: 'now', label: t('PIPELINES.EXECUTIONS.ASSET.NOW_PROCESSING') },
          { id: 'history', label: t('PIPELINES.EXECUTIONS.ASSET.HISTORY') },
        ]}
        activeChip={section}
        onChipChange={setSection}
        chipGroupLabel={t('PIPELINES.EXECUTIONS.ASSET.CHIP_GROUP_LABEL')}
      />

      {/* The stories these runs belong to, summarised server-side (E-5). */}
      {assetId && <AssetStoriesSummary assetId={assetId} />}

      {live.length === 0 && past.length === 0 && (
        <p className="p-2 text-sm text-text-tertiary" data-testid="asset-pipelines-no-matches">
          {t('PIPELINES.EXECUTIONS.ASSET.NO_MATCHES')}
        </p>
      )}

      {live.length > 0 && (
        <section data-testid="now-processing">
          <h4 className="text-[10px] font-semibold uppercase tracking-wide text-text-tertiary">
            {t('PIPELINES.EXECUTIONS.ASSET.RUNNING_RUNS', { count: live.length })}
          </h4>
          <div className="mt-1.5 space-y-2">
            {live.map((e) => (
              <RunCard
                key={e.executionId}
                execution={e}
                live
                assetId={assetId}
                onOpenExecution={onOpenExecution}
                renderProducedDetail={renderProducedDetail}
                disclosure={command}
                defaultOpen={e.executionId === newestId}
              />
            ))}
          </div>
        </section>
      )}

      {past.length > 0 && (
        <section data-testid="asset-history">
          <h4 className="text-[10px] font-semibold uppercase tracking-wide text-text-tertiary">
            {t('PIPELINES.EXECUTIONS.ASSET.PAST_RUNS', { count: past.length })}
          </h4>
          <div className="mt-1.5 space-y-2">
            {past.map((e) => (
              <RunCard
                key={e.executionId}
                execution={e}
                live={false}
                assetId={assetId}
                onOpenExecution={onOpenExecution}
                renderProducedDetail={renderProducedDetail}
                disclosure={command}
                defaultOpen={e.executionId === newestId}
              />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
