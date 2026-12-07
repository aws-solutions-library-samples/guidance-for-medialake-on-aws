/**
 * ProducedRepProvenance — provenance facts the run card does not already carry.
 *
 * Rendered INSIDE a run card's produced-representation row, and deliberately
 * narrow: only the facts the executions API cannot supply for that row.
 *
 * WHY IT IS THIS SMALL
 * The Pipelines tab used to stack a full provenance card per representation
 * beneath the run history. On a single-run video asset that produced a
 * "Produced by Default-Video-Pipeline" line five times on one screen — once in
 * the run card header and once per representation — plus "Node
 * representation-register v1.0.0" four times, identical in every card because it
 * names the node TYPE. The run card row already says `made by register_scrub`,
 * which identifies the specific step AND deep-links to its logs, so the
 * provenance card's headline was strictly less informative than the row it sat
 * below. It also fetched a friendly pipeline name from the very executions array
 * the history above renders, which is the clearest evidence the two were the
 * same fact twice.
 *
 * So this component renders what genuinely is not on that row:
 *
 * - **when** the representation was produced (the run card has the run's START
 *   time; a 31-minute video pipeline finishes its outputs at four different
 *   times, and only the per-representation record knows them);
 * - **its consumed inputs**, when the run-graph recorded any;
 * - **the lineage entry point** for this specific representation.
 *
 * Everything else — pipeline name, pipeline version, status, run link — stays
 * where it was already correct: the run card and its header.
 *
 * Additive, like the card it replaces: while provenance is loading, absent from
 * the run-graph (404), or forbidden (403), this renders nothing and the row is
 * exactly as it was.
 */

import { useState } from 'react';
import { Network } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { formatDateTime } from '../../utils/metadata-formatters';
import { useRepresentationProvenance } from '../../api/provenance';
import { ProvenanceInputs } from './ProvenanceInputs';
import { LineageExplorer } from '../lineage/LineageExplorer';

export interface ProducedRepProvenanceProps {
  /** Owning asset id (query-key scope). */
  assetId: string;
  /** The produced representation this row is about. */
  representationId: string;
  /** Open a producing execution in the drawer (passed to the lineage explorer). */
  onOpenExecution?: (executionId: string) => void;
  className?: string;
}

export function ProducedRepProvenance({
  assetId,
  representationId,
  onOpenExecution,
  className,
}: ProducedRepProvenanceProps) {
  const { t } = useI18n(['assets']);
  const { data, isPending, isError } = useRepresentationProvenance(assetId, representationId);
  const [explorerOpen, setExplorerOpen] = useState(false);

  // Additive: nothing while loading, on error (403/404), or when the run-graph
  // has no producing run for this representation.
  if (isPending || isError || !data?.producedBy) return null;

  const { producedBy, inputs } = data;
  const when = producedBy.completedAt || producedBy.startedAt;

  return (
    <div
      className={clsx('flex flex-col gap-1', className)}
      data-testid="produced-rep-provenance"
      data-representation-id={representationId}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        {when && (
          <span className="text-[10px] text-text-tertiary">
            {t('PROVENANCE.PRODUCED_AT', { when: formatDateTime(when) })}
          </span>
        )}
        {/* No "View execution" here: this row lives inside the run card, and
            the card itself already opens that run. A second control to the same
            place would only make the reader wonder how they differ. */}
        <button
          type="button"
          onClick={() => setExplorerOpen(true)}
          className={clsx(
            'ml-auto inline-flex shrink-0 items-center gap-1 text-[10px] text-text-secondary',
            'hover:text-primary hover:underline',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded'
          )}
          data-testid="produced-explore-lineage"
        >
          <Network aria-hidden className="h-2.5 w-2.5" />
          {t('LINEAGE.EXPLORE_ACTION')}
        </button>
      </div>

      <ProvenanceInputs inputs={inputs} compact />

      {explorerOpen && (
        <LineageExplorer
          isOpen={explorerOpen}
          onClose={() => setExplorerOpen(false)}
          assetId={assetId}
          representationId={representationId}
          onOpenExecution={onOpenExecution}
        />
      )}
    </div>
  );
}
