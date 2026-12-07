/**
 * ProvenanceLine
 *
 * The provenance card for a representation whose producing run is NOT on screen.
 *
 * WHEN THIS RENDERS — AND WHEN IT MUST NOT
 * It used to render for EVERY representation, stacked beneath the run history in
 * the Pipelines tab. That made the tab state the same fact twice: on a
 * single-run video asset "Produced by Default-Video-Pipeline" appeared five
 * times on one screen — once in the run card header, once per representation —
 * and "Node representation-register v1.0.0" four times, identical in every card
 * because it names the node TYPE while the run card row above already named the
 * specific step (`made by register_scrub`) and deep-linked to its logs. The
 * strongest evidence they were one fact: this card's friendly pipeline name is
 * looked up in the executions array the history above is rendering.
 *
 * So the caller now passes {@link ProvenanceLineProps.visibleExecutionIds} and
 * this card stands down whenever the producing run is one of them — the run card
 * says it better. What is left is the case the card was actually designed for
 * and is the only reader of: a representation whose producer is NOT in view — a
 * run beyond the fetched page, a draft run, or one belonging to a different
 * asset's pipeline. There the pipeline name, node and time are the only account
 * of where the representation came from.
 *
 * The per-representation facts that ARE additive to a visible run card (when it
 * was produced, its consumed inputs, its lineage) moved onto that card's own
 * produced row — see {@link ProducedRepProvenance}.
 *
 * Additive by design: while provenance is loading, errored (403/404), or simply
 * absent from the run-graph, this renders nothing.
 */

import { useState } from 'react';
import { GitBranch, Network } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import { formatDateTime } from '../../utils/metadata-formatters';
import { useRepresentationProvenance } from '../../api/provenance';
import { ProvenanceInputs } from './ProvenanceInputs';
import { LineageExplorer } from '../lineage/LineageExplorer';

/**
 * Last-resort display for a pipeline with no resolvable name: enough of the id
 * to identify the run, without pasting a full UUID into prose.
 */
function shortId(id: string): string {
  return id.length > 8 ? `${id.slice(0, 8)}…` : id;
}

export interface ProvenanceLineProps {
  /** Owning asset id (query-key scope). */
  assetId: string;
  /** The produced representation this line explains. */
  representationId: string;
  /** Readable label for the representation (purposes). */
  representationLabel?: string;
  /**
   * Friendly pipeline names by pipeline id, when the caller knows them. The
   * provenance graph stores only the id, so without this the line can show
   * only a shortened id — never a raw UUID.
   */
  pipelineNames?: Map<string, string>;
  /** Open the producing execution in the existing observability surface. */
  onOpenExecution?: (executionId: string) => void;
  /**
   * Execution ids the surface is ALREADY showing as run cards.
   *
   * When the producing run is one of them this card renders nothing: the run
   * card names the pipeline, its version, its status and the specific step that
   * made this representation, so repeating a weaker version of that below the
   * list was pure duplication. Omit the prop to render unconditionally (the
   * original behaviour), which is what a surface with no run list wants.
   */
  visibleExecutionIds?: ReadonlySet<string>;
  /** Optional className for additional styling */
  className?: string;
}

export function ProvenanceLine({
  assetId,
  representationId,
  representationLabel,
  pipelineNames,
  onOpenExecution,
  visibleExecutionIds,
  className,
}: ProvenanceLineProps) {
  const { t } = useI18n(['assets']);
  const { data, isPending, isError } = useRepresentationProvenance(assetId, representationId);
  const [explorerOpen, setExplorerOpen] = useState(false);

  // Additive: no line while loading, on error (403/404), or when the
  // run-graph has no producing run for this representation.
  if (isPending || isError || !data?.producedBy) return null;

  const { producedBy, pipelineRun, inputs } = data;

  // Stand down when the producing run is already a card on this surface. The
  // provenance graph's `pipelineRunId` IS the executions API's `executionId` —
  // which is why "View execution" below can open it — so the two lists are
  // directly comparable.
  if (pipelineRun?.pipelineRunId && visibleExecutionIds?.has(pipelineRun.pipelineRunId)) {
    return null;
  }
  // The provenance graph stores only the pipeline id, so the friendly name has
  // to come from a caller that already knows it. Falling back to a SHORT id is
  // the last resort — this line used to read "Produced by 5a0aa272-…
  // vunknown", naming nothing the reader recognises. (The durable fix is for
  // the graph to carry the name; until then this keeps the line readable
  // without adding a fetch to a leaf component.)
  const pipelineLabel = pipelineRun
    ? [
        pipelineNames?.get(pipelineRun.pipelineId) ?? shortId(pipelineRun.pipelineId),
        pipelineRun.draftId
          ? t('PROVENANCE.DRAFT')
          : // A version of '' / 'unknown' is ABSENT — not a version called
            // "unknown", which is what produced the literal "vunknown".
            pipelineRun.pipelineVersion && pipelineRun.pipelineVersion !== 'unknown'
            ? t('PROVENANCE.PIPELINE_VERSION', { version: pipelineRun.pipelineVersion })
            : '',
      ]
        .filter(Boolean)
        .join(' ')
    : '';
  const when = producedBy.completedAt || producedBy.startedAt;

  return (
    <section
      className={clsx(surfaceClasses('card'), 'space-y-2 p-3', className)}
      aria-label={t('PROVENANCE.ARIA_LABEL', { representationId })}
      data-testid="provenance-line"
    >
      <div className="flex items-center gap-2">
        <GitBranch aria-hidden className="h-4 w-4 text-text-secondary" />
        <h5 className="text-xs font-medium text-text-secondary">
          {t('PROVENANCE.TITLE')}
          {representationLabel ? ` — ${representationLabel}` : ''}
        </h5>
      </div>

      <div className="space-y-1 text-sm">
        <p className="text-text">
          <span className="text-text-secondary">{t('PROVENANCE.PRODUCED_BY')} </span>
          {pipelineLabel && <span className="font-medium">{pipelineLabel}</span>}
        </p>
        <p className="text-text-secondary">
          {t('PROVENANCE.NODE', {
            nodeId: producedBy.nodeId,
            nodeVersion: producedBy.nodeVersion,
          })}
        </p>
        {when && (
          <p className="text-text-secondary">
            {t('PROVENANCE.PRODUCED_AT', { when: formatDateTime(when) })}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-3">
          {pipelineRun?.pipelineRunId && onOpenExecution && (
            <button
              type="button"
              onClick={() => onOpenExecution(pipelineRun.pipelineRunId)}
              className={clsx(
                'text-sm text-primary underline-offset-2 hover:underline',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded'
              )}
              data-testid="provenance-view-execution"
            >
              {t('PROVENANCE.VIEW_EXECUTION')}
            </button>
          )}
          {/* Explore lineage — opens the derivation
              tree explorer seeded on this representation. */}
          <button
            type="button"
            onClick={() => setExplorerOpen(true)}
            className={clsx(
              'inline-flex items-center gap-1 text-sm text-primary underline-offset-2 hover:underline',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded'
            )}
            data-testid="provenance-explore-lineage"
          >
            <Network aria-hidden className="h-3.5 w-3.5" />
            {t('LINEAGE.EXPLORE_ACTION')}
          </button>
        </div>
      </div>

      <ProvenanceInputs inputs={inputs} />

      {explorerOpen && (
        <LineageExplorer
          isOpen={explorerOpen}
          onClose={() => setExplorerOpen(false)}
          assetId={assetId}
          representationId={representationId}
          onOpenExecution={onOpenExecution}
        />
      )}
    </section>
  );
}
